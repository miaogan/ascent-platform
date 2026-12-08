// Package host 负责拉起并管理 Python 运行时宿主进程。
//
// 为什么不是 Go 直接拉起那 8 个服务：那些服务依赖 Python 的
// mp.Queue / mp.Value——它们是 Python 运行时对象，只能由 Python 侧创建后
// 通过 spawn 继承给子进程。Go 无法构造，所以 P0 阶段由 Go 管理一个
// Python 宿主（services.runtime），宿主再去管那些服务。等 P1 把队列换成
// 语言中立的 shm_ring + 描述符之后，这道边界就可以直接消掉。
package host

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync"
	"time"

	"ldt/orchestrator/internal/proto"
)

// Options 描述如何拉起宿主。
type Options struct {
	PythonBin     string    // 空则自动探测 python3 / python
	WorkingDir    string    // 项目根目录（需含 libs/ 与 services/），空则当前目录
	ConfigPath    string    // 空则 configs/default.yaml
	Mode          string    // mirror | avatar，空则 mirror
	NoServices    bool      // 只开控制通道、不拉起模型进程
	Stdout        io.Writer // 空则 os.Stdout
	Stderr        io.Writer // 空则 os.Stderr
	AcceptTimeout time.Duration
}

// Host 是一个受编排的 Python 运行时宿主进程。
type Host struct {
	opts   Options
	ln     net.Listener
	token  string
	cmd    *exec.Cmd
	client *proto.Client

	closed  chan struct{} // cmd.Wait() 返回后关闭
	waitErr error         // 仅在 closed 之后读取，靠 channel 建立 happens-before
	killOne sync.Once
}

// Start 监听回环端口 → 拉起宿主 → 等待宿主回连并握手。
func Start(opts Options) (*Host, error) {
	if opts.ConfigPath == "" {
		opts.ConfigPath = "configs/default.yaml"
	}
	if opts.Mode == "" {
		opts.Mode = "mirror"
	}
	if opts.WorkingDir == "" {
		opts.WorkingDir = "."
	}
	if opts.Stdout == nil {
		opts.Stdout = os.Stdout
	}
	if opts.Stderr == nil {
		opts.Stderr = os.Stderr
	}
	if opts.AcceptTimeout == 0 {
		opts.AcceptTimeout = 30 * time.Second
	}

	bin := opts.PythonBin
	if bin == "" {
		b, err := DetectPythonIn(opts.WorkingDir)
		if err != nil {
			return nil, err
		}
		bin = b
	}

	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		return nil, fmt.Errorf("监听回环控制端口失败: %w", err)
	}
	token, err := randToken()
	if err != nil {
		ln.Close()
		return nil, fmt.Errorf("生成控制 token 失败: %w", err)
	}

	args := []string{
		"-m", "services.runtime",
		"--config", opts.ConfigPath,
		"--mode", opts.Mode,
		"--control-addr", ln.Addr().String(),
		"--control-token", token,
	}
	if opts.NoServices {
		args = append(args, "--no-services")
	}

	cmd := exec.Command(bin, args...)
	cmd.Dir = opts.WorkingDir
	cmd.Stdout = opts.Stdout
	cmd.Stderr = opts.Stderr

	if err := cmd.Start(); err != nil {
		ln.Close()
		return nil, fmt.Errorf("启动 Python 宿主失败(%s): %w", bin, err)
	}

	h := &Host{opts: opts, ln: ln, token: token, cmd: cmd, closed: make(chan struct{})}
	go h.reap()

	if tl, ok := ln.(*net.TCPListener); ok {
		_ = tl.SetDeadline(time.Now().Add(opts.AcceptTimeout))
	}
	conn, err := ln.Accept()
	ln.Close()
	if err != nil {
		h.Kill()
		return nil, fmt.Errorf("等待宿主回连超时（%s）: %w", opts.AcceptTimeout, err)
	}

	client, err := proto.HandshakeServer(conn, token)
	if err != nil {
		conn.Close()
		h.Kill()
		return nil, fmt.Errorf("控制通道握手失败: %w", err)
	}
	h.client = client
	return h, nil
}

// reap 等待子进程退出，并记录退出状态。
func (h *Host) reap() {
	h.waitErr = h.cmd.Wait()
	close(h.closed)
}

// Call 转发一条控制命令给宿主。
func (h *Host) Call(cmd string, payload map[string]any) (json.RawMessage, error) {
	if h.client == nil {
		return nil, errors.New("控制通道尚未建立")
	}
	return h.client.Call(cmd, payload)
}

// Exited 在宿主进程退出后关闭，可用于监听异常退出。
func (h *Host) Exited() <-chan struct{} { return h.closed }

// Wait 阻塞到宿主退出，返回其退出错误（正常退出为 nil 或 *exec.ExitError）。
func (h *Host) Wait() error {
	<-h.closed
	return h.waitErr
}

// Alive 报告宿主进程是否仍在运行。
func (h *Host) Alive() bool {
	select {
	case <-h.closed:
		return false
	default:
		return true
	}
}

// PID 返回宿主进程号。
func (h *Host) PID() int {
	if h.cmd.Process == nil {
		return 0
	}
	return h.cmd.Process.Pid
}

// Kill 强杀宿主进程（幂等）。
func (h *Host) Kill() {
	h.killOne.Do(func() {
		if h.cmd.Process != nil {
			_ = h.cmd.Process.Kill()
		}
	})
}

// Shutdown 优雅停：先请宿主自行停止全部服务并退出，超时则强杀。
// 这条路径是"退出不再卡住"的关键——宿主退出前会走 Supervisor.stop(force=True)，
// 再退出解释器；等到超时才落到 Kill，避免把服务变成孤儿进程。
func (h *Host) Shutdown(timeout time.Duration) error {
	if timeout <= 0 {
		timeout = 6 * time.Second
	}
	if h.client != nil {
		_, _ = h.client.Call("shutdown", nil)
	}
	select {
	case <-h.closed:
		return h.closeConn()
	case <-time.After(timeout):
	}
	h.Kill()
	select {
	case <-h.closed:
	case <-time.After(2 * time.Second):
	}
	return h.closeConn()
}

func (h *Host) closeConn() error {
	if h.client != nil {
		return h.client.Close()
	}
	return nil
}

// DetectPython 探测可用的 Python 解释器（自动定位项目根，见 DetectPythonIn）。
func DetectPython() (string, error) {
	return DetectPythonIn("")
}

// DetectPythonIn 探测可用的 Python 解释器。
//
// 光找到二进制是不够的：Windows 上 PATH 里的 python.exe 常常是系统 Python，
// 没装 pyyaml / numpy，拉起来立刻 ModuleNotFoundError。所以这里逐个候选
// 真跑一次 ``-c "import yaml, numpy"`` 验证，通过才算可用。
//
// 发现优先级（高 → 低）：
//  1. 环境变量 LDT_PYTHON —— 显式指定，最优先。
//  2. 项目根 `.ldt-python` 指针文件 —— 项目级约定。内容就一行：解释器路径
//     （可为绝对路径，或相对项目根的相对路径）。解决「项目用 conda/venv 环境
//     但该环境不在 PATH 前列」的常见情况：本仓库跑测试用的是 conda cosyvoice
//     环境，PATH 里却只有缺依赖的系统/管理 python。
//  3. PATH 里的 python3 / python —— 兜底。
//
// root 为项目根（含 contracts/services.json 的那级）；空则从当前工作目录向上
// 自动定位。找不到项目根时跳过第 2 步，不视为错误。
func DetectPythonIn(root string) (string, error) {
	if v := strings.TrimSpace(os.Getenv("LDT_PYTHON")); v != "" {
		if err := probePython(v); err != nil {
			return "", fmt.Errorf("LDT_PYTHON=%q 不可用: %w", v, err)
		}
		return v, nil
	}
	var tried []string
	// 第 2 步：项目根 .ldt-python 指针
	if root == "" {
		root = findProjectRoot()
	}
	if root != "" {
		if p, ok := readPythonPointer(root); ok {
			tried = append(tried, p)
			if err := probePython(p); err == nil {
				return p, nil
			}
			// 指针存在但不可用：继续往 PATH 找，不立即报错（容错）
		}
	}
	// 第 3 步：PATH 兜底
	for _, name := range []string{"python3", "python"} {
		p, err := exec.LookPath(name)
		if err != nil {
			continue
		}
		tried = append(tried, p)
		if err := probePython(p); err != nil {
			continue // 找到了但缺依赖：继续找下一个，别把不可用的交出去
		}
		return p, nil
	}
	if len(tried) == 0 {
		return "", errors.New("找不到 python3 / python，请用 --python 指定解释器路径")
	}
	return "", fmt.Errorf("找到 %d 个 Python 但都缺依赖（需要 yaml + numpy）：%v；"+
		"请在项目根建 .ldt-python 写入解释器路径、pip install -r requirements.txt，"+
		"或用 --python / LDT_PYTHON 指向已装好依赖的解释器",
		len(tried), tried)
}

// readPythonPointer 读项目根的 .ldt-python 指针文件。
// 返回 (解释器绝对路径, 文件是否存在且非空)。相对路径按项目根解析。
func readPythonPointer(root string) (string, bool) {
	data, err := os.ReadFile(filepath.Join(root, ".ldt-python"))
	if err != nil {
		return "", false
	}
	// 取第一个非空、非注释行
	for _, line := range strings.Split(string(data), "\n") {
		line = strings.TrimSpace(line)
		if line == "" || strings.HasPrefix(line, "#") {
			continue
		}
		if !filepath.IsAbs(line) {
			line = filepath.Join(root, line)
		}
		return filepath.Clean(line), true
	}
	return "", false
}

// findProjectRoot 从当前工作目录向上找含 contracts/services.json 的项目根。
// 找不到返回空串（不视为错误，调用方回退到 PATH 探测）。
func findProjectRoot() string {
	dir, err := os.Getwd()
	if err != nil {
		return ""
	}
	for {
		if _, err := os.Stat(filepath.Join(dir, "contracts", "services.json")); err == nil {
			return dir
		}
		parent := filepath.Dir(dir)
		if parent == dir {
			return ""
		}
		dir = parent
	}
}

// probePython 验证解释器能 import 运行时必需的最小依赖集。
func probePython(bin string) error {
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
	defer cancel()
	cmd := exec.CommandContext(ctx, bin, "-c", "import yaml, numpy")
	out, err := cmd.CombinedOutput()
	if err != nil {
		return fmt.Errorf("%s: %s", err, strings.TrimSpace(string(out)))
	}
	return nil
}

func randToken() (string, error) {
	b := make([]byte, 32)
	if _, err := rand.Read(b); err != nil {
		return "", err
	}
	return hex.EncodeToString(b), nil
}
