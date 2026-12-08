// Package api 提供 HTTP 控制面，语义与迁移前的 FastAPI 服务对齐。
//
// 合规红线：控制面只允许绑定回环地址，否则拒绝启动（见 Listen）。
// 这里不直接依赖 host 包，而是面向一个 Caller 抽象，便于用假实现在单测里
// 验证端点行为，无需真正拉起 Python。
package api

import (
	"encoding/json"
	"fmt"
	"io"
	"log/slog"
	"net"
	"net/http"
	"net/http/httputil"
	"net/url"
	"strconv"
	"strings"
	"time"
)

// Caller 是与运行时宿主通信的最小抽象。
type Caller interface {
	Call(cmd string, payload map[string]any) (json.RawMessage, error)
}

// controlCmds 是允许通过 /api/control 下发的命令白名单。
// 与迁移前 FastAPI 的行为一致：白名单外的命令直接 400。
var controlCmds = map[string]bool{
	"start":       true,
	"stop":        true,
	"set_model":   true,
	"set_pitch":   true,
	"set_buffer":  true,
	"mute":        true,
	"set_mode":    true,
	"set_profile": true,
}

// Server 是控制面 HTTP 处理器。
//
// L0 网关：同一个监听口上，/api/* 归控制面（进程生命周期），其余路径原样转发
// 给 Python 业务 API（默认 127.0.0.1:8766）。这样桌面端只需要记住一个地址，
// 而鉴权/限流/CORS 这类横切逻辑以后可以整体收在这一层。
type Server struct {
	caller     Caller
	onShutdown func()
	log        *slog.Logger
	proxy      *httputil.ReverseProxy // nil = 未启用转发（纯控制面）
	upstream   *url.URL
}

// New 构造控制面。onShutdown 在收到 /api/shutdown 后被异步调用一次。
func New(caller Caller, onShutdown func()) *Server {
	return &Server{caller: caller, onShutdown: onShutdown, log: slog.Default()}
}

// NewGateway 在控制面之外挂上业务转发。upstream 形如 http://127.0.0.1:8766。
//
// 只接受回环上游：网关本身只绑回环，转发目标跑到局域网另一台机器上就没有
// 任何一处边界是清楚的——那属于 L1（Nacos 寻址）该解决的事，不在这一层开后门。
func NewGateway(caller Caller, onShutdown func(), upstream string) (*Server, error) {
	s := New(caller, onShutdown)
	u, err := url.Parse(strings.TrimRight(upstream, "/"))
	if err != nil {
		return nil, fmt.Errorf("非法上游地址 %q: %w", upstream, err)
	}
	if u.Scheme == "" || u.Host == "" {
		return nil, fmt.Errorf("上游地址需形如 http://127.0.0.1:8766，当前为 %q", upstream)
	}
	if !isLoopback(u.Hostname()) {
		return nil, fmt.Errorf("拒绝启用：上游必须回环，当前为 %q", u.Host)
	}

	p := httputil.NewSingleHostReverseProxy(u)
	// 真实来源 IP 必须由网关写入唯一可信值：Python 侧按 X-Forwarded-For 最后一跳
	// 判定「是不是本机」，从而决定无令牌请求算不算 admin。
	// 用 Rewrite（而非 Director）——它先清空客户端自带的 XFF，再让我们写 peer 地址，
	// 否则局域网设备塞一个 "127.0.0.1" 就能冒充本机提权。
	// 必须清掉 NewSingleHostReverseProxy 自带的 Director——ReverseProxy 要求
	// Director 与 Rewrite 二者只能有一个。
	p.Director = nil
	p.Rewrite = func(pr *httputil.ProxyRequest) {
		pr.SetURL(u)
		ip := pr.In.RemoteAddr
		if host, _, err := net.SplitHostPort(ip); err == nil {
			ip = host
		}
		pr.Out.Header.Set("X-Forwarded-For", ip)
	}
	p.ErrorHandler = func(w http.ResponseWriter, r *http.Request, err error) {
		// 上游没起来是本地开发最常见的情形（比如只启动了网关）。给一句能直接
		// 照做的错误，而不是裸的 502。
		s.log.Error("上游转发失败", "path", r.URL.Path, "upstream", u.String(), "err", err)
		writeError(w, http.StatusBadGateway,
			fmt.Sprintf("上游不可达 %s（Python API 是否已启动？）: %v", u.String(), err))
	}
	s.proxy, s.upstream = p, u
	return s, nil
}

// Handler 返回路由表。
func (s *Server) Handler() http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("/api/health", s.health)
	mux.HandleFunc("/api/config", s.config)
	mux.HandleFunc("/api/control", s.control)
	mux.HandleFunc("/api/logs", s.logs)
	mux.HandleFunc("/api/shutdown", s.shutdown)
	mux.HandleFunc("/api/upstream", s.upstreamStatus)
	mux.HandleFunc("/", s.root)
	return mux
}

func (s *Server) health(w http.ResponseWriter, r *http.Request) {
	if !requireMethod(w, r, http.MethodGet) {
		return
	}
	data, err := s.caller.Call("health", nil)
	s.writeData(w, data, err)
}

func (s *Server) config(w http.ResponseWriter, r *http.Request) {
	if !requireMethod(w, r, http.MethodGet) {
		return
	}
	data, err := s.caller.Call("config", nil)
	s.writeData(w, data, err)
}

func (s *Server) logs(w http.ResponseWriter, r *http.Request) {
	if !requireMethod(w, r, http.MethodGet) {
		return
	}
	n := 200
	if raw := r.URL.Query().Get("n"); raw != "" {
		if v, err := strconv.Atoi(raw); err == nil && v > 0 {
			n = v
		}
	}
	data, err := s.caller.Call("logs", map[string]any{"n": n})
	if err != nil {
		s.writeData(w, nil, err)
		return
	}
	var payload struct {
		Lines string `json:"lines"`
	}
	if err := json.Unmarshal(data, &payload); err != nil {
		s.writeData(w, nil, fmt.Errorf("解析 logs 响应失败: %w", err))
		return
	}
	w.Header().Set("Content-Type", "text/plain; charset=utf-8")
	_, _ = io.WriteString(w, payload.Lines)
}

func (s *Server) control(w http.ResponseWriter, r *http.Request) {
	if !requireMethod(w, r, http.MethodPost) {
		return
	}
	var body struct {
		Cmd     string         `json:"cmd"`
		Payload map[string]any `json:"payload"`
	}
	if err := json.NewDecoder(io.LimitReader(r.Body, 1<<20)).Decode(&body); err != nil {
		writeError(w, http.StatusBadRequest, fmt.Sprintf("invalid json: %v", err))
		return
	}
	if !controlCmds[body.Cmd] {
		writeError(w, http.StatusBadRequest, fmt.Sprintf("unknown cmd %s", body.Cmd))
		return
	}
	data, err := s.caller.Call(body.Cmd, body.Payload)
	s.writeData(w, data, err)
}

func (s *Server) shutdown(w http.ResponseWriter, r *http.Request) {
	if !requireMethod(w, r, http.MethodPost) {
		return
	}
	if _, err := s.caller.Call("shutdown", nil); err != nil {
		writeError(w, http.StatusBadGateway, err.Error())
		return
	}
	w.Header().Set("Content-Type", "application/json; charset=utf-8")
	_, _ = io.WriteString(w, `{"ok":true}`)
	if s.onShutdown != nil {
		go s.onShutdown()
	}
}

// writeData 把宿主的原始响应直接透传，保证字段与迁移前逐一对齐。
func (s *Server) writeData(w http.ResponseWriter, data json.RawMessage, err error) {
	if err != nil {
		s.log.Error("控制命令失败", "err", err)
		writeError(w, http.StatusBadGateway, err.Error())
		return
	}
	w.Header().Set("Content-Type", "application/json; charset=utf-8")
	if len(data) == 0 {
		data = json.RawMessage(`{}`)
	}
	_, _ = w.Write(data)
}

// root 是兜底路由：/api/* 归控制面（未知端点直接 404，绝不透传给业务侧，
// 否则 Python 以后新增一个 /api/xxx 就会和控制面撞名）；其余路径转发给业务 API。
func (s *Server) root(w http.ResponseWriter, r *http.Request) {
	if r.URL.Path == "/api" || strings.HasPrefix(r.URL.Path, "/api/") {
		writeError(w, http.StatusNotFound, fmt.Sprintf("未知控制端点 %s", r.URL.Path))
		return
	}
	if s.proxy != nil {
		s.proxy.ServeHTTP(w, r)
		return
	}
	s.index(w, r)
}

// upstreamStatus 报告转发目标 + 一次真实探测（GET /health），用来回答
// "网关到底通没通"——不是回显配置，而是真打一次上游。
func (s *Server) upstreamStatus(w http.ResponseWriter, r *http.Request) {
	if !requireMethod(w, r, http.MethodGet) {
		return
	}
	if s.upstream == nil {
		writeError(w, http.StatusNotFound, "未启用业务转发（--upstream 为空）")
		return
	}
	target := s.upstream.String() + "/health"
	client := &http.Client{Timeout: 3 * time.Second}
	start := time.Now()
	resp, err := client.Get(target)
	latency := time.Since(start).Milliseconds()
	if err != nil {
		writeError(w, http.StatusBadGateway,
			fmt.Sprintf("上游不可达 %s: %v", target, err))
		return
	}
	defer resp.Body.Close()
	body, _ := io.ReadAll(io.LimitReader(resp.Body, 4096))
	w.Header().Set("Content-Type", "application/json; charset=utf-8")
	_ = json.NewEncoder(w).Encode(map[string]any{
		"ok":         resp.StatusCode < 400,
		"upstream":   s.upstream.String(),
		"target":     target,
		"status":     resp.StatusCode,
		"latency_ms": latency,
		"body":       string(body),
	})
}

func (s *Server) index(w http.ResponseWriter, r *http.Request) {
	if r.URL.Path != "/" {
		http.NotFound(w, r)
		return
	}
	w.Header().Set("Content-Type", "text/html; charset=utf-8")
	_, _ = io.WriteString(w, indexHTML)
}

func requireMethod(w http.ResponseWriter, r *http.Request, method string) bool {
	if r.Method != method {
		w.Header().Set("Allow", method)
		writeError(w, http.StatusMethodNotAllowed, "method not allowed")
		return false
	}
	return true
}

func writeError(w http.ResponseWriter, code int, msg string) {
	w.Header().Set("Content-Type", "application/json; charset=utf-8")
	w.WriteHeader(code)
	body, _ := json.Marshal(map[string]any{"ok": false, "error": msg})
	_, _ = w.Write(body)
}

// Listen 校验并绑定监听地址。非回环一律拒绝（合规要求）。
func Listen(addr string) (net.Listener, error) {
	host, _, err := net.SplitHostPort(addr)
	if err != nil {
		return nil, fmt.Errorf("非法监听地址 %q: %w", addr, err)
	}
	if !isLoopback(host) {
		return nil, fmt.Errorf("拒绝启动：控制面必须绑定回环地址，当前为 %q", host)
	}
	return net.Listen("tcp", addr)
}

func isLoopback(host string) bool {
	switch strings.ToLower(strings.Trim(host, "[]")) {
	case "127.0.0.1", "localhost", "::1":
		return true
	}
	return false
}

const indexHTML = `<!doctype html>
<html lang="zh-CN"><meta charset="utf-8"><title>Digital Human</title>
<style>
 body{font:14px/1.6 system-ui;max-width:680px;margin:40px auto;color:#222}
 button{padding:6px 14px;margin:4px;border:1px solid #ccc;border-radius:6px;background:#fff;cursor:pointer}
 pre{background:#f6f6f6;padding:12px;border-radius:8px;font-size:12px;overflow:auto}
</style>
<h2>Digital Human 控制台</h2>
<p>仅本机可访问。所有处理均在本地完成。</p>
<div>
 <button onclick="ctl('start')">启动</button>
 <button onclick="ctl('stop')">停止</button>
 <button onclick="ctl('set_mode',{mode:'mirror'})">替身模式</button>
 <button onclick="ctl('set_mode',{mode:'avatar'})">自主对话</button>
 <button onclick="ctl('set_profile',{profile:'private'})">私下</button>
 <button onclick="ctl('set_profile',{profile:'public'})">对外</button>
 <button onclick="ctl('mute',{value:true})">静音</button>
 <button onclick="ctl('mute',{value:false})">取消静音</button>
 <button onclick="ctl('set_pitch',{value:Number(prompt('pitch 半音',0)||0)})">设置音高</button>
</div>
<p id="mode"></p>
<pre id="out">loading...</pre>
<script>
async function refresh(){
  const j=await (await fetch('/api/health')).json();
  const g=j.gpu||{};
  document.getElementById('mode').textContent =
    '模式：'+((j.supervisor||{}).mode||'-')+' ｜ GPU：'+(g.vram_used_mb||'?')+'/'+(g.vram_total_mb||'?')+' MB '+(g.over_budget?'⚠️ 超 7GB':'');
  document.getElementById('out').textContent=JSON.stringify(j,null,2);
}
async function ctl(cmd,payload={}){await fetch('/api/control',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({cmd,payload})});refresh()}
refresh();setInterval(refresh,2000)
</script>
</html>
`
