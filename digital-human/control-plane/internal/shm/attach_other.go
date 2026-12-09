//go:build !windows

package shm

import (
	"fmt"
	"os"
	"path/filepath"
	"runtime"
	"syscall"
)

// attachOS 挂接 Python multiprocessing.shared_memory 创建的 POSIX 共享段。
// Linux 上段文件路径是 /dev/shm/<name>；macOS 用 /var/shm/<name>（TMPDIR）。
func attachOS(name string, size int) ([]byte, func(), error) {
	var path string
	switch runtime.GOOS {
	case "linux":
		path = filepath.Join("/dev/shm", name)
	case "darwin":
		path = filepath.Join(os.Getenv("TMPDIR"), name)
		if os.Getenv("TMPDIR") == "" {
			path = filepath.Join("/tmp", name)
		}
	default:
		return nil, nil, fmt.Errorf("平台 %s 暂不支持 shm attach", runtime.GOOS)
	}

	fd, err := syscall.Open(path, syscall.O_RDONLY, 0)
	if err != nil {
		return nil, nil, fmt.Errorf("打开共享段 %q 失败: %w", path, err)
	}
	base, err := syscall.Mmap(fd, 0, size, syscall.PROT_READ, syscall.MAP_SHARED)
	syscall.Close(fd)
	if err != nil {
		return nil, nil, fmt.Errorf("mmap %q 失败: %w", path, err)
	}
	closeFn := func() { _ = syscall.Munmap(base) }
	return base, closeFn, nil
}
