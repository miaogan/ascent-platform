package host

import (
	"os"
	"os/exec"
	"path/filepath"
	"testing"
)

// 造一个带 contracts/services.json 的假项目根，返回其路径。
func fakeProjectRoot(t *testing.T) string {
	t.Helper()
	root := t.TempDir()
	if err := os.MkdirAll(filepath.Join(root, "contracts"), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(root, "contracts", "services.json"),
		[]byte("{}"), 0o644); err != nil {
		t.Fatal(err)
	}
	return root
}

// 一个能通过 probe 的「假 python」：用当前 Go 测试二进制模拟不行，
// 这里改用「写一个不存在的路径」与「写一个真解释器路径」两类用例区分。
// 真解释器用 ProbePython 真实存在的——多数开发机有 python；若没有则跳过。

func TestReadPythonPointer_Absolute(t *testing.T) {
	root := fakeProjectRoot(t)
	want := filepath.Join(t.TempDir(), "python.exe")
	if err := os.WriteFile(filepath.Join(root, ".ldt-python"),
		[]byte("# 注释\n\n"+want+"\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	p, ok := readPythonPointer(root)
	if !ok {
		t.Fatal("应读到指针")
	}
	// Clean 后路径分隔符随平台；比较时用 filepath.Clean 对齐
	if p != filepath.Clean(want) {
		t.Fatalf("got %q want %q", p, filepath.Clean(want))
	}
}

func TestReadPythonPointer_RelativeResolvedAgainstRoot(t *testing.T) {
	root := fakeProjectRoot(t)
	if err := os.WriteFile(filepath.Join(root, ".ldt-python"),
		[]byte(".venv/Scripts/python.exe\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	p, ok := readPythonPointer(root)
	if !ok {
		t.Fatal("应读到指针")
	}
	want := filepath.Join(root, ".venv", "Scripts", "python.exe")
	if p != want {
		t.Fatalf("相对路径未按项目根解析: got %q want %q", p, want)
	}
}

func TestReadPythonPointer_Missing(t *testing.T) {
	root := fakeProjectRoot(t)
	if _, ok := readPythonPointer(root); ok {
		t.Fatal("无指针文件不应命中")
	}
}

func TestReadPythonPointer_Empty(t *testing.T) {
	root := fakeProjectRoot(t)
	if err := os.WriteFile(filepath.Join(root, ".ldt-python"),
		[]byte("# 只有注释和空行\n\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	if _, ok := readPythonPointer(root); ok {
		t.Fatal("空指针不应命中")
	}
}

func TestDetectPythonIn_PointerTakesPrecedence(t *testing.T) {
	// 用真解释器做指针，验证它能被优先选中（前提是机器上有可用 python）。
	py := findUsablePython(t)
	if py == "" {
		t.Skip("本机无可用 python（带 yaml+numpy），跳过")
	}
	root := fakeProjectRoot(t)
	if err := os.WriteFile(filepath.Join(root, ".ldt-python"),
		[]byte(py+"\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	t.Setenv("LDT_PYTHON", "") // 确保不干扰
	got, err := DetectPythonIn(root)
	if err != nil {
		t.Fatalf("DetectPythonIn 失败: %v", err)
	}
	if got != filepath.Clean(py) {
		t.Fatalf("未选中指针解释器: got %q want %q", got, filepath.Clean(py))
	}
}

func TestDetectPythonIn_EnvWins(t *testing.T) {
	py := findUsablePython(t)
	if py == "" {
		t.Skip("本机无可用 python，跳过")
	}
	root := fakeProjectRoot(t)
	// 指针指向一个肯定不存在的路径；若 LDT_PYTHON 生效则应忽略指针
	if err := os.WriteFile(filepath.Join(root, ".ldt-python"),
		[]byte("/nonexistent/python\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	t.Setenv("LDT_PYTHON", py)
	got, err := DetectPythonIn(root)
	if err != nil {
		t.Fatalf("DetectPythonIn 失败: %v", err)
	}
	if got != py {
		t.Fatalf("LDT_PYTHON 未优先: got %q want %q", got, py)
	}
}

func TestDetectPythonIn_BadPointerFallsThrough(t *testing.T) {
	// 指针指向不存在路径：应容错跳过、不立即报错，最终落到 PATH 或报缺依赖。
	root := fakeProjectRoot(t)
	if err := os.WriteFile(filepath.Join(root, ".ldt-python"),
		[]byte("/nonexistent/python-xyz\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	t.Setenv("LDT_PYTHON", "")
	// 不强制要求成功（PATH 可能也无可用 python），只要求「不因坏指针 panic/误判成功」
	got, err := DetectPythonIn(root)
	if err == nil && got == "/nonexistent/python-xyz" {
		t.Fatal("坏指针不应被当成可用解释器")
	}
}

// findUsablePython 在常见位置找一个能 import yaml+numpy 的解释器；找不到返回空。
func findUsablePython(t *testing.T) string {
	t.Helper()
	candidates := []string{}
	for _, name := range []string{"python3", "python"} {
		if p, err := exec.LookPath(name); err == nil {
			candidates = append(candidates, p)
		}
	}
	if configured := os.Getenv("LDT_PYTHON"); configured != "" {
		candidates = append(candidates, configured)
	}
	for _, c := range candidates {
		if probePython(c) == nil {
			return c
		}
	}
	return ""
}
