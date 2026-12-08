// Package proto 定义 Go 编排器与 Python 运行时宿主之间的控制协议。
//
// 传输：回环 TCP（Windows 上同样可用，见迁移方案 §4.3），启动时用一次性
// token 握手确认身份。
// 帧格式：JSON Lines —— 每行一个 JSON 对象。用 encoding/json 的
// Encoder/Decoder 天然满足：Encode 会补一个换行，Decoder 会忽略空白。
package proto

import (
	"encoding/json"
	"errors"
	"fmt"
	"net"
	"strconv"
	"sync"
)

// Request 由编排器发给运行时宿主。
type Request struct {
	ID      string         `json:"id,omitempty"`
	Cmd     string         `json:"cmd"`
	Token   string         `json:"token,omitempty"`
	Payload map[string]any `json:"payload,omitempty"`
}

// Response 由运行时宿主回给编排器。
type Response struct {
	ID    string          `json:"id"`
	OK    bool            `json:"ok"`
	Error string          `json:"error,omitempty"`
	Data  json.RawMessage `json:"data,omitempty"`
}

// Err 把远端的错误响应转成本地 error。
func (r Response) Err() error {
	if r.OK {
		return nil
	}
	if r.Error == "" {
		return fmt.Errorf("远端返回失败但未给出原因")
	}
	return fmt.Errorf("远端错误: %s", r.Error)
}

// Client 是串行化的控制通道客户端。
//
// 控制面是低频操作（切模式、调参），并发没有收益，反而要处理响应与请求的
// 配对，所以这里用互斥锁把 Call 串行化。
type Client struct {
	conn net.Conn
	enc  *json.Encoder
	dec  *json.Decoder
	mu   sync.Mutex
	seq  int
}

// NewClient 基于已建立的连接创建一个客户端。
func NewClient(conn net.Conn) *Client {
	return &Client{
		conn: conn,
		enc:  json.NewEncoder(conn),
		dec:  json.NewDecoder(conn),
	}
}

// HandshakeServer 在被动侧完成握手。
//
// 方向约定：Python 宿主是主动方——它回连编排器后先发
// {"cmd":"hello","token":...}，由编排器校验 token 并回一个 ack。
// 校验通过后返回的 Client 直接复用同一对 Encoder/Decoder（解码器已缓冲的
// 后续字节不会丢）。
func HandshakeServer(conn net.Conn, token string) (*Client, error) {
	dec := json.NewDecoder(conn)
	enc := json.NewEncoder(conn)

	var req Request
	if err := dec.Decode(&req); err != nil {
		return nil, fmt.Errorf("读取握手请求失败: %w", err)
	}
	if req.Cmd != "hello" {
		_ = enc.Encode(Response{OK: false, Error: "expected hello"})
		return nil, fmt.Errorf("握手协议错误: 期望 hello，收到 %q", req.Cmd)
	}
	if req.Token != token {
		_ = enc.Encode(Response{OK: false, Error: "bad token"})
		return nil, errors.New("控制通道 token 校验失败")
	}
	if err := enc.Encode(Response{ID: req.ID, OK: true, Data: json.RawMessage(`{"ready":true}`)}); err != nil {
		return nil, fmt.Errorf("握手应答写入失败: %w", err)
	}
	return &Client{conn: conn, enc: enc, dec: dec}, nil
}

// Call 发一条命令并同步等待响应的 data 部分。
func (c *Client) Call(cmd string, payload map[string]any) (json.RawMessage, error) {
	c.mu.Lock()
	defer c.mu.Unlock()

	c.seq++
	id := strconv.Itoa(c.seq)
	if err := c.enc.Encode(Request{ID: id, Cmd: cmd, Payload: payload}); err != nil {
		return nil, fmt.Errorf("发送 %s 失败: %w", cmd, err)
	}
	var resp Response
	if err := c.dec.Decode(&resp); err != nil {
		return nil, fmt.Errorf("读取 %s 响应失败: %w", cmd, err)
	}
	if resp.ID != id {
		return nil, fmt.Errorf("响应 id 不匹配: 期望 %s 实际 %s", id, resp.ID)
	}
	if err := resp.Err(); err != nil {
		return nil, err
	}
	return resp.Data, nil
}

// Close 关闭底层连接。
func (c *Client) Close() error { return c.conn.Close() }
