package proto

import (
	"encoding/json"
	"net"
	"testing"
	"time"
)

// 用 net.Pipe 模拟一条连接，验证 JSON Lines 的请求/响应配对与错误传播。
func TestClientCallRoundTrip(t *testing.T) {
	clientConn, serverConn := net.Pipe()
	defer clientConn.Close()
	defer serverConn.Close()

	client := NewClient(clientConn)

	go func() {
		dec := json.NewDecoder(serverConn)
		enc := json.NewEncoder(serverConn)
		var req Request
		if err := dec.Decode(&req); err != nil {
			return
		}
		_ = enc.Encode(Response{ID: req.ID, OK: true, Data: json.RawMessage(`{"pong":true}`)})

		if err := dec.Decode(&req); err != nil {
			return
		}
		_ = enc.Encode(Response{ID: req.ID, OK: false, Error: "boom"})
	}()

	_ = serverConn.SetDeadline(time.Now().Add(5 * time.Second))

	data, err := client.Call("ping", nil)
	if err != nil {
		t.Fatalf("第一次调用应成功: %v", err)
	}
	if string(data) != `{"pong":true}` {
		t.Fatalf("data 不匹配: %s", data)
	}

	if _, err := client.Call("ping", nil); err == nil {
		t.Fatal("远端 ok=false 时应返回错误")
	}
}

func TestResponseErr(t *testing.T) {
	if err := (Response{OK: true}).Err(); err != nil {
		t.Fatalf("ok=true 不应报错: %v", err)
	}
	if err := (Response{OK: false, Error: "x"}).Err(); err == nil {
		t.Fatal("ok=false 应报错")
	}
}

// 宿主是主动方：连上后先发 hello+token，编排器（本函数）校验并回 ack。
func TestHandshakeServerAcceptsToken(t *testing.T) {
	orchSide, hostSide := net.Pipe()
	defer orchSide.Close()
	defer hostSide.Close()

	clientCh := make(chan *Client, 1)
	go func() {
		c, err := HandshakeServer(orchSide, "secret")
		if err != nil {
			t.Errorf("握手应成功: %v", err)
		}
		clientCh <- c
	}()

	enc := json.NewEncoder(hostSide)
	dec := json.NewDecoder(hostSide)
	if err := enc.Encode(Request{Cmd: "hello", Token: "secret"}); err != nil {
		t.Fatalf("发送握手失败: %v", err)
	}
	var ack Response
	if err := dec.Decode(&ack); err != nil {
		t.Fatalf("读握手应答失败: %v", err)
	}
	if !ack.OK {
		t.Fatalf("握手应被接受，实际: %s", ack.Error)
	}

	client := <-clientCh
	if client == nil {
		t.Fatal("握手未返回客户端")
	}

	go func() {
		var req Request
		if err := dec.Decode(&req); err != nil {
			return
		}
		_ = enc.Encode(Response{ID: req.ID, OK: true, Data: json.RawMessage(`{"pong":true}`)})
	}()
	data, err := client.Call("ping", nil)
	if err != nil {
		t.Fatalf("握手后的调用应成功: %v", err)
	}
	if string(data) != `{"pong":true}` {
		t.Fatalf("data 不匹配: %s", data)
	}
}

func TestHandshakeServerRejectsBadToken(t *testing.T) {
	orchSide, hostSide := net.Pipe()
	defer orchSide.Close()
	defer hostSide.Close()

	go func() { _, _ = HandshakeServer(orchSide, "secret") }()

	if err := json.NewEncoder(hostSide).Encode(Request{Cmd: "hello", Token: "wrong"}); err != nil {
		t.Fatalf("发送握手失败: %v", err)
	}
	var ack Response
	if err := json.NewDecoder(hostSide).Decode(&ack); err != nil {
		t.Fatalf("读应答失败: %v", err)
	}
	if ack.OK {
		t.Fatal("错误 token 必须被拒绝")
	}
}
