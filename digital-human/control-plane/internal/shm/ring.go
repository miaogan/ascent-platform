// Package shm 提供对 Python libs.shm_ring 创建的共享内存段的只读 attach。
//
// 这是 P1.0 原型的技术前提验证：Go 能否按同一布局读取 Python 写入的帧。
// 布局必须与 backend/libs/shm_ring.py 逐字节一致：
//
//	[ readers: int32 × slots ][ cursor: int32 ][ seq: uint64 ]
//	[ frame 0 ][ frame 1 ] ... [ frame N-1 ]
//
// 平台差异（命名与映射方式）由 attach_windows.go / attach_other.go 处理。
package shm

import (
	"encoding/binary"
	"fmt"
)

// Layout 描述共享段的几何参数，必须与 Python 侧 create() 的参数一致。
type Layout struct {
	Width    int
	Height   int
	Slots    int
	Channels int
}

// HeaderBytes 返回元数据区大小。Python 侧：slots*4 + 4 + 8。
func (l Layout) HeaderBytes() int {
	return l.Slots*4 + 4 + 8
}

// FrameBytes 返回单帧字节数。
func (l Layout) FrameBytes() int {
	if l.Width <= 0 || l.Height <= 0 || l.Channels <= 0 {
		return 0
	}
	return l.Width * l.Height * l.Channels // uint8，itemsize=1
}

// TotalBytes 返回共享段应有总大小。
func (l Layout) TotalBytes() int {
	return l.HeaderBytes() + l.FrameBytes()*l.Slots
}

// Validate 检查参数合法性。
func (l Layout) Validate() error {
	if l.Width <= 0 || l.Height <= 0 || l.Channels <= 0 {
		return fmt.Errorf("width/height/channels 必须为正，当前 %+v", l)
	}
	if l.Slots < 1 {
		return fmt.Errorf("slots 至少为 1，当前 %d", l.Slots)
	}
	return nil
}

// FrameRef 对应 Python 侧放进 mp.Queue 的小描述符。
type FrameRef struct {
	PTSNS   uint64
	FrameID uint64
	Slot    int32
	Seq     uint64
}

// Ring 是一个已映射的共享段视图，只读。
type Ring struct {
	layout Layout
	base   []byte
	close  func()
}

// Attach 按名字挂接共享段。
func Attach(name string, layout Layout) (*Ring, error) {
	if err := layout.Validate(); err != nil {
		return nil, err
	}
	base, closeFn, err := attachOS(name, layout.TotalBytes())
	if err != nil {
		return nil, err
	}
	if len(base) < layout.TotalBytes() {
		closeFn()
		return nil, fmt.Errorf("共享段 %q 只有 %d 字节，需要 %d", name, len(base), layout.TotalBytes())
	}
	return &Ring{layout: layout, base: base, close: closeFn}, nil
}

// Close 解除映射。Go 侧永远不 unlink——那是 Python 创建者的职责。
func (r *Ring) Close() {
	if r.close != nil {
		r.close()
		r.close = nil
	}
}

// Seq 读取元数据区的序号。Python 侧每 put 一次 +1。
func (r *Ring) Seq() uint64 {
	return binary.LittleEndian.Uint64(r.base[r.layout.Slots*4+4:])
}

// Readers 返回指定槽位的读者计数（Python 侧用于防覆盖）。
func (r *Ring) Readers(slot int) int32 {
	if slot < 0 || slot >= r.layout.Slots {
		return -1
	}
	return int32(binary.LittleEndian.Uint32(r.base[slot*4:]))
}

// Frame 返回指定槽位的帧视图（零拷贝，只读语义）。
//
// 注意：Python 侧可能在任何时候覆盖该槽位（当读者计数为 0 时）。Go 侧若要
// 保证读到稳定帧，需要与 Python 的锁/读者计数协议对接；本原型只做布局验证，
// 读者保护由调用方约定（例如 Python 侧暂时 acquire 住该槽）。
func (r *Ring) Frame(slot int) ([]byte, error) {
	if slot < 0 || slot >= r.layout.Slots {
		return nil, fmt.Errorf("槽位越界 %d（共 %d 槽）", slot, r.layout.Slots)
	}
	start := r.layout.HeaderBytes() + slot*r.layout.FrameBytes()
	end := start + r.layout.FrameBytes()
	return r.base[start:end], nil
}

// Pixel 返回指定槽位首像素的 BGR 三个通道值，便于跨语言一致性校验。
func (r *Ring) Pixel(slot int) ([3]byte, error) {
	frame, err := r.Frame(slot)
	if err != nil {
		return [3]byte{}, err
	}
	if len(frame) < 3 {
		return [3]byte{}, fmt.Errorf("帧太短 %d", len(frame))
	}
	return [3]byte{frame[0], frame[1], frame[2]}, nil
}
