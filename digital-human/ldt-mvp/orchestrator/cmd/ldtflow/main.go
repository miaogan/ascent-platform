// ldtflow 是 Digital Human 的 Go 编排器 + 控制面（迁移方案 P0）。
//
// 职责
// ----
//  1. 以子进程方式拉起 Python 运行时宿主 services.runtime，由它去管理那 8 个
//     模型/媒体进程——Go 侧既不必要（也不可行）创建 Python 的 mp 对象；
//  2. 暴露与迁移前 FastAPI 语义对齐的控制面（仅回环）；
//  3. 进程生命周期：宿主异常退出可感知、Ctrl+C 优雅全停。
//
// 用法
// ----
//
//	ldtflow --config configs/default.yaml --mode mirror
//	ldtflow --dry-run                        # 配置校验（委托 Python，单一校验源）
//	ldtflow --listen 127.0.0.1:8765 --python /usr/bin/python3
//	ldtflow --no-services                    # 只开控制通道，验证编排边界
//
// 启动前会先加载并校验服务契约注册表 contracts/services.json；非法即拒绝启动。
package main

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"log"
	"net/http"
	"os"
	"os/exec"
	"os/signal"
	"path/filepath"
	"syscall"
	"time"

	"ldt/orchestrator/internal/api"
	"ldt/orchestrator/internal/contracts"
	"ldt/orchestrator/internal/host"
)

func main() {
	var (
		configPath = flag.String("config", "configs/default.yaml", "配置路径")
		mode       = flag.String("mode", "mirror", "运行模式：mirror | avatar")
		listenAddr = flag.String("listen", "127.0.0.1:8765", "控制面监听地址（仅回环）")
		dryRun     = flag.Bool("dry-run", false, "只校验配置，不拉起任何进程")
		pythonBin  = flag.String("python", "", "Python 解释器路径（默认自动探测 python3/python）")
		root       = flag.String("root", ".", "项目根目录（需含 libs/ 与 services/）")
		noServices = flag.Bool("no-services", false, "只开控制通道、不拉起模型进程")
		upstream   = flag.String("upstream", "http://127.0.0.1:8766",
			"业务 API 上游（非 /api/* 路径原样转发到这里）；传空串则退化为纯控制面")
		contractsPath = flag.String("contracts", "contracts/services.json",
			"服务契约注册表路径（启动前校验，非法即拒绝启动）")
	)
	flag.Parse()

	if *mode != "mirror" && *mode != "avatar" {
		log.Fatalf("非法 --mode=%q（应为 mirror 或 avatar）", *mode)
	}

	// 契约门禁：注册表非法就不启动。契约自称"唯一事实源"，那就必须成为启动的前置条件，
	// 否则它迟早退化成一份没人看的文档。校验规则与 Python 侧 libs/contracts.py 等价。
	reg, err := contracts.Load(resolvePath(*root, *contractsPath))
	if err != nil {
		log.Fatalf("契约校验失败:\n%v", err)
	}
	log.Printf("契约已加载 v%s | %d 服务 / %d 主题 | 主时钟 %s",
		reg.ContractVersion, len(reg.Services), len(reg.Topics), reg.ClockAuthority())

	if *dryRun {
		os.Exit(runDryRun(*pythonBin, *root, *configPath))
	}
	if err := run(*pythonBin, *root, *configPath, *mode, *listenAddr, *noServices, *upstream); err != nil {
		log.Fatalf("启动失败: %v", err)
	}
}

// resolvePath 把相对路径按项目根目录解析：--config/--contracts 都是相对 --root 说的，
// 与 host 启动 Python 时设置的 WorkingDir 保持同一基准。
func resolvePath(root, p string) string {
	if p == "" || filepath.IsAbs(p) {
		return p
	}
	return filepath.Join(root, p)
}

// runDryRun 把配置校验委托给 Python 的 services.supervisor。
//
// 刻意不在 Go 侧重写一份校验器：配置的唯一真相源在 libs/config.py，
// 两份校验规则迟早会漂移。等 P1 Go 直接接管服务、不再依赖 Python 校验时，
// 再把校验迁到 Go。
func runDryRun(pythonBin, root, configPath string) int {
	bin := pythonBin
	if bin == "" {
		p, err := host.DetectPythonIn(root)
		if err != nil {
			fmt.Fprintln(os.Stderr, err)
			return 2
		}
		bin = p
	}
	cmd := exec.Command(bin, "-m", "services.supervisor", "--config", configPath, "--dry-run")
	cmd.Dir = root
	cmd.Stdout, cmd.Stderr, cmd.Stdin = os.Stdout, os.Stderr, os.Stdin

	if err := cmd.Run(); err != nil {
		var exitErr *exec.ExitError
		if errors.As(err, &exitErr) {
			return exitErr.ExitCode()
		}
		fmt.Fprintf(os.Stderr, "dry-run 执行失败: %v\n", err)
		return 2
	}
	return 0
}

func run(pythonBin, root, configPath, mode, listenAddr string, noServices bool, upstream string) error {
	ln, err := api.Listen(listenAddr)
	if err != nil {
		return err
	}

	h, err := host.Start(host.Options{
		PythonBin:  pythonBin,
		WorkingDir: root,
		ConfigPath: configPath,
		Mode:       mode,
		NoServices: noServices,
	})
	if err != nil {
		ln.Close()
		return err
	}

	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()

	// L0 网关：/api/* 是控制面，其余路径转发给 Python 业务 API。
	// 上游为空则保持旧行为（纯控制面，业务仍由桌面端直连 8766）。
	handler := api.New(h, stop).Handler()
	if upstream != "" {
		gw, err := api.NewGateway(h, stop, upstream)
		if err != nil {
			_ = h.Shutdown(3 * time.Second)
			ln.Close()
			return err
		}
		handler = gw.Handler()
		log.Printf("业务转发: %s → %s（非 /api/* 路径原样透传）", ln.Addr(), upstream)
	}

	// 控制面收到 /api/shutdown 时，通过 stop() 走同一条优雅退出路径
	srv := &http.Server{Handler: handler}
	serveErr := make(chan error, 1)
	go func() {
		if err := srv.Serve(ln); err != nil && !errors.Is(err, http.ErrServerClosed) {
			serveErr <- err
		}
	}()
	log.Printf("控制面: http://%s（宿主 pid=%d, mode=%s）", ln.Addr(), h.PID(), mode)

	// 宿主异常退出（服务崩溃全停 / 被外部杀掉）→ 立即收尾，不留孤儿子进程
	go func() {
		<-h.Exited()
		serveErr <- fmt.Errorf("运行时宿主已退出: %v", h.Wait())
	}()

	select {
	case <-ctx.Done():
		log.Print("收到停止信号，正在优雅退出…")
	case err := <-serveErr:
		log.Printf("异常：%v，正在收尾…", err)
	}

	shutdownCtx, cancel := context.WithTimeout(context.Background(), 8*time.Second)
	defer cancel()
	if err := srv.Shutdown(shutdownCtx); err != nil {
		log.Printf("关闭控制面出错: %v", err)
	}
	return h.Shutdown(6 * time.Second)
}
