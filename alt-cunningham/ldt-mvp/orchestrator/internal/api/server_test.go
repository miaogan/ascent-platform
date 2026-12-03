package api

import (
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

// fakeCaller 记录收到的命令，并按预设返回数据，避免单测依赖真实 Python 宿主。
type fakeCaller struct {
	lastCmd     string
	lastPayload map[string]any
	data        json.RawMessage
	err         error
}

func (f *fakeCaller) Call(cmd string, payload map[string]any) (json.RawMessage, error) {
	f.lastCmd, f.lastPayload = cmd, payload
	return f.data, f.err
}

func newTestServer(c *fakeCaller) http.Handler {
	return New(c, func() {}).Handler()
}

func TestHealthPassthrough(t *testing.T) {
	c := &fakeCaller{data: json.RawMessage(`{"healthy":true,"gpu":{"available":false}}`)}
	rec := httptest.NewRecorder()
	newTestServer(c).ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "/api/health", nil))

	if rec.Code != http.StatusOK {
		t.Fatalf("状态码 = %d", rec.Code)
	}
	if c.lastCmd != "health" {
		t.Fatalf("应调用 health，实际 %q", c.lastCmd)
	}
	if !strings.Contains(rec.Body.String(), `"healthy":true`) {
		t.Fatalf("字段未透传: %s", rec.Body.String())
	}
}

func TestControlRejectsUnknownCmd(t *testing.T) {
	c := &fakeCaller{data: json.RawMessage(`{}`)}
	body := strings.NewReader(`{"cmd":"rm -rf","payload":{}}`)
	rec := httptest.NewRecorder()
	newTestServer(c).ServeHTTP(rec, httptest.NewRequest(http.MethodPost, "/api/control", body))

	if rec.Code != http.StatusBadRequest {
		t.Fatalf("未知命令应 400，实际 %d", rec.Code)
	}
	if c.lastCmd != "" {
		t.Fatalf("未知命令不应转发，实际调用了 %q", c.lastCmd)
	}
}

func TestControlForwardsPayload(t *testing.T) {
	c := &fakeCaller{data: json.RawMessage(`{"ok":true,"state":{"mode":"avatar"}}`)}
	body := strings.NewReader(`{"cmd":"set_mode","payload":{"mode":"avatar"}}`)
	rec := httptest.NewRecorder()
	newTestServer(c).ServeHTTP(rec, httptest.NewRequest(http.MethodPost, "/api/control", body))

	if rec.Code != http.StatusOK {
		t.Fatalf("状态码 = %d", rec.Code)
	}
	if c.lastCmd != "set_mode" || c.lastPayload["mode"] != "avatar" {
		t.Fatalf("转发参数不对: cmd=%q payload=%v", c.lastCmd, c.lastPayload)
	}
}

func TestBackendErrorBecomes502(t *testing.T) {
	c := &fakeCaller{err: errors.New("远端错误: boom")}
	rec := httptest.NewRecorder()
	newTestServer(c).ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "/api/health", nil))

	if rec.Code != http.StatusBadGateway {
		t.Fatalf("宿主失败应 502，实际 %d", rec.Code)
	}
}

func TestLogsReturnsPlainText(t *testing.T) {
	c := &fakeCaller{data: json.RawMessage(`{"lines":"line1\nline2"}`)}
	rec := httptest.NewRecorder()
	newTestServer(c).ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "/api/logs?n=2", nil))

	if rec.Code != http.StatusOK {
		t.Fatalf("状态码 = %d", rec.Code)
	}
	if got := rec.Body.String(); got != "line1\nline2" {
		t.Fatalf("日志内容不对: %q", got)
	}
	if c.lastPayload["n"] != 2 {
		t.Fatalf("n 未透传: %v", c.lastPayload["n"])
	}
}

func TestListenRejectsNonLoopback(t *testing.T) {
	for _, addr := range []string{"0.0.0.0:8765", "192.168.1.10:8765"} {
		if _, err := Listen(addr); err == nil {
			t.Fatalf("%s 应被拒绝（合规红线）", addr)
		}
	}
	ln, err := Listen("127.0.0.1:0")
	if err != nil {
		t.Fatalf("回环地址应可绑定: %v", err)
	}
	_ = ln.Close()
}

// ---------------------------------------------------------------- L0 网关

// newUpstream 起一个假的 Python 业务 API，记录最后一次请求。
func newUpstream(t *testing.T) (*httptest.Server, *upstreamHit) {
	t.Helper()
	hit := &upstreamHit{}
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		body, _ := io.ReadAll(r.Body)
		hit.path, hit.method, hit.body = r.URL.Path, r.Method, string(body)
		w.Header().Set("Content-Type", "application/json; charset=utf-8")
		_, _ = io.WriteString(w, `{"reply":"你好，我是溟月"}`)
	}))
	t.Cleanup(srv.Close)
	return srv, hit
}

type upstreamHit struct {
	path, method, body string
}

func newGatewayServer(t *testing.T, upstream string) http.Handler {
	t.Helper()
	gw, err := NewGateway(&fakeCaller{data: json.RawMessage(`{"healthy":true}`)}, func() {}, upstream)
	if err != nil {
		t.Fatalf("构造网关失败: %v", err)
	}
	return gw.Handler()
}

func TestGatewayProxiesBusinessPaths(t *testing.T) {
	up, hit := newUpstream(t)
	h := newGatewayServer(t, up.URL)

	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "/health", nil))
	if rec.Code != http.StatusOK {
		t.Fatalf("状态码 = %d", rec.Code)
	}
	if hit.path != "/health" {
		t.Fatalf("路径应原样透传，实际 %q", hit.path)
	}
	if !strings.Contains(rec.Body.String(), "溟月") {
		t.Fatalf("上游响应未透传: %s", rec.Body.String())
	}
}

func TestGatewayForwardsPostBody(t *testing.T) {
	up, hit := newUpstream(t)
	h := newGatewayServer(t, up.URL)

	body := strings.NewReader(`{"text":"在吗","persona_id":"alpha"}`)
	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, httptest.NewRequest(http.MethodPost, "/chat", body))
	if rec.Code != http.StatusOK {
		t.Fatalf("状态码 = %d", rec.Code)
	}
	if hit.method != http.MethodPost {
		t.Fatalf("方法应保持 POST，实际 %s", hit.method)
	}
	if !strings.Contains(hit.body, "persona_id") {
		t.Fatalf("请求体未透传: %q", hit.body)
	}
}

func TestGatewayKeepsControlPathsLocal(t *testing.T) {
	up, hit := newUpstream(t)
	c := &fakeCaller{data: json.RawMessage(`{"healthy":true,"from":"caller"}`)}
	gw, err := NewGateway(c, func() {}, up.URL)
	if err != nil {
		t.Fatalf("构造网关失败: %v", err)
	}
	rec := httptest.NewRecorder()
	gw.Handler().ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "/api/health", nil))

	if rec.Code != http.StatusOK || c.lastCmd != "health" {
		t.Fatalf("/api/health 应走控制面: code=%d cmd=%q", rec.Code, c.lastCmd)
	}
	if hit.path != "" {
		t.Fatalf("控制面端点不应被转发，上游收到了 %q", hit.path)
	}
}

func TestGatewayUnknownAPIPathIs404(t *testing.T) {
	up, hit := newUpstream(t)
	h := newGatewayServer(t, up.URL)

	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "/api/nope", nil))
	if rec.Code != http.StatusNotFound {
		t.Fatalf("未知控制端点应 404，实际 %d", rec.Code)
	}
	if hit.path != "" {
		t.Fatalf("/api/* 不应透传，上游收到了 %q", hit.path)
	}
}

func TestGatewayUnreachableUpstreamIs502(t *testing.T) {
	// 127.0.0.1:1 基本不会有服务在听
	h := newGatewayServer(t, "http://127.0.0.1:1")
	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "/health", nil))

	if rec.Code != http.StatusBadGateway {
		t.Fatalf("上游不可达应 502，实际 %d", rec.Code)
	}
	if !strings.Contains(rec.Body.String(), "上游不可达") {
		t.Fatalf("错误信息应可照做: %s", rec.Body.String())
	}
}

func TestNewGatewayRejectsNonLoopbackUpstream(t *testing.T) {
	if _, err := NewGateway(&fakeCaller{}, func() {}, "http://192.168.1.10:8766"); err == nil {
		t.Fatal("非回环上游应被拒绝")
	}
	if _, err := NewGateway(&fakeCaller{}, func() {}, "127.0.0.1:8766"); err == nil {
		t.Fatal("缺 scheme 的上游应被拒绝")
	}
}

func TestUpstreamStatusReportsRealProbe(t *testing.T) {
	up, _ := newUpstream(t)
	gw, err := NewGateway(&fakeCaller{}, func() {}, up.URL)
	if err != nil {
		t.Fatalf("构造网关失败: %v", err)
	}
	rec := httptest.NewRecorder()
	gw.Handler().ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "/api/upstream", nil))

	if rec.Code != http.StatusOK {
		t.Fatalf("状态码 = %d", rec.Code)
	}
	var payload map[string]any
	if err := json.Unmarshal(rec.Body.Bytes(), &payload); err != nil {
		t.Fatalf("响应不是 JSON: %v", err)
	}
	if payload["ok"] != true || payload["upstream"] != up.URL {
		t.Fatalf("探测结果不对: %v", payload)
	}
}

func TestGatewayForwardsRealClientIPAndStripsSpoof(t *testing.T) {
	// Python 侧靠 X-Forwarded-For 最后一跳判断「是不是本机」——本机才享受
	// 无令牌 = admin。所以网关必须：清掉客户端自带的 XFF，再写入真实 peer。
	var got string
	upstream := httptest.NewServer(http.HandlerFunc(
		func(w http.ResponseWriter, r *http.Request) {
			got = r.Header.Get("X-Forwarded-For")
			_, _ = io.WriteString(w, `{"ok":true}`)
		}))
	t.Cleanup(upstream.Close)

	gw, err := NewGateway(&fakeCaller{}, func() {}, upstream.URL)
	if err != nil {
		t.Fatalf("构造网关失败: %v", err)
	}
	req := httptest.NewRequest(http.MethodGet, "http://gateway.local/chat", nil)
	req.RemoteAddr = "192.168.1.77:54321"
	req.Header.Set("X-Forwarded-For", "127.0.0.1") // 伪造本机来源，必须被丢弃
	rec := httptest.NewRecorder()
	gw.Handler().ServeHTTP(rec, req)

	if rec.Code != http.StatusOK {
		t.Fatalf("状态码 = %d, body=%s", rec.Code, rec.Body.String())
	}
	if got != "192.168.1.77" {
		t.Fatalf("X-Forwarded-For = %q，应为真实 peer 且不含伪造值", got)
	}
}
