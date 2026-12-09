// shmprobe 读取 Python libs.shm_ring 创建的共享内存段，输出 JSON 供跨语言验证。
//
// 用法：
//
//	shmprobe --name wnsm_xxxx --width 16 --height 12 --slots 3
//
// 输出：{"seq":N,"readers":[...],"pixels":[{"slot":0,"bgr":[10,0,0]},...]}
package main

import (
	"encoding/json"
	"flag"
	"fmt"
	"os"

	"ldt/orchestrator/internal/shm"
)

type pixelOut struct {
	Slot int32   `json:"slot"`
	BGR  [3]byte `json:"bgr"`
}

type output struct {
	Seq     uint64     `json:"seq"`
	Readers []int32    `json:"readers"`
	Pixels  []pixelOut `json:"pixels"`
	Total   int        `json:"total_bytes"`
}

func main() {
	name := flag.String("name", "", "Python 共享段名（wnsm_xxx / psm_xxx）")
	width := flag.Int("width", 0, "帧宽")
	height := flag.Int("height", 0, "帧高")
	slots := flag.Int("slots", 0, "槽位数")
	channels := flag.Int("channels", 3, "通道数")
	flag.Parse()

	if *name == "" || *slots < 1 {
		fmt.Fprintln(os.Stderr, "必须传 --name 和 --slots")
		os.Exit(2)
	}

	layout := shm.Layout{
		Width: *width, Height: *height, Slots: *slots, Channels: *channels,
	}
	ring, err := shm.Attach(*name, layout)
	if err != nil {
		fmt.Fprintln(os.Stderr, "attach 失败:", err)
		os.Exit(1)
	}
	defer ring.Close()

	out := output{
		Seq:     ring.Seq(),
		Readers: make([]int32, *slots),
		Pixels:  make([]pixelOut, 0, *slots),
		Total:   layout.TotalBytes(),
	}
	for i := 0; i < *slots; i++ {
		out.Readers[i] = ring.Readers(i)
		px, err := ring.Pixel(i)
		if err != nil {
			fmt.Fprintln(os.Stderr, "读像素失败:", err)
			os.Exit(1)
		}
		out.Pixels = append(out.Pixels, pixelOut{Slot: int32(i), BGR: px})
	}

	if err := json.NewEncoder(os.Stdout).Encode(out); err != nil {
		fmt.Fprintln(os.Stderr, "输出 JSON 失败:", err)
		os.Exit(1)
	}
}
