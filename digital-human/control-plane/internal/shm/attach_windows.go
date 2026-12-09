//go:build windows

package shm

import (
	"fmt"
	"unsafe"

	"golang.org/x/sys/windows"
)

var procOpenFileMappingW = windows.NewLazySystemDLL("kernel32.dll").NewProc("OpenFileMappingW")

// attachOS 打开 Python multiprocessing.shared_memory 在 Windows 上创建的
// file mapping object。名字形如 "wnsm_xxxxxxxx"，直接传给 OpenFileMappingW。
func attachOS(name string, size int) ([]byte, func(), error) {
	namePtr, err := windows.UTF16PtrFromString(name)
	if err != nil {
		return nil, nil, fmt.Errorf("共享段名非法 %q: %w", name, err)
	}

	r1, _, callErr := procOpenFileMappingW.Call(
		uintptr(windows.FILE_MAP_READ),
		0, // bInheritHandle
		uintptr(unsafe.Pointer(namePtr)),
	)
	if r1 == 0 {
		return nil, nil, fmt.Errorf("OpenFileMappingW(%q) 失败: %v", name, callErr)
	}
	handle := windows.Handle(r1)

	addr, err := windows.MapViewOfFile(handle, windows.FILE_MAP_READ, 0, 0, uintptr(size))
	if err != nil {
		_ = windows.CloseHandle(handle)
		return nil, nil, fmt.Errorf("MapViewOfFile(%q, %d) 失败: %w", name, size, err)
	}

	// addr 来自 x/sys 的返回值；转换成只读切片供上层解析。
	base := unsafe.Slice((*byte)(unsafe.Pointer(addr)), size)
	closeFn := func() {
		_ = windows.UnmapViewOfFile(addr)
		_ = windows.CloseHandle(handle)
	}
	return base, closeFn, nil
}
