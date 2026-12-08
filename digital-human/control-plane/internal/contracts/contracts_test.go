package contracts

import (
	"encoding/json"
	"os"
	"strings"
	"testing"
)

// 相对本包目录：internal/contracts → control-plane → digital-human/backend
const registryPath = "../../../backend/contracts/services.json"

// 与 Python 侧 supervisor.QUEUE_SIZES 一致（跨语言读同一份注册表必须得到同一容量）
var expectedCapacities = map[string]int{
	"raw_frames":            2,
	"swapped_frames":        2,
	"video_ready":           2,
	"raw_audio":             8,
	"converted_audio":       8,
	"converted_audio_mouth": 8,
	"singing_audio":         8,
	"audio_ready":           8,
	"audio_clock":           1,
}

func loadRaw(t *testing.T) *Registry {
	t.Helper()
	b, err := os.ReadFile(registryPath)
	if err != nil {
		t.Fatalf("读取注册表失败: %v", err)
	}
	var r Registry
	if err := json.Unmarshal(b, &r); err != nil {
		t.Fatalf("注册表不是合法 JSON: %v", err)
	}
	return &r
}

func topicIdx(t *testing.T, r *Registry, name string) int {
	t.Helper()
	for i := range r.Topics {
		if r.Topics[i].Name == name {
			return i
		}
	}
	t.Fatalf("注册表缺少主题 %s", name)
	return -1
}

func boolPtr(b bool) *bool { return &b }

// ---------------------------------------------------------------- 正向

func TestLoadRealRegistry(t *testing.T) {
	r, err := Load(registryPath)
	if err != nil {
		t.Fatalf("真实注册表必须通过校验，实际失败:\n%v", err)
	}
	if r.ContractVersion != "1.1.0" {
		t.Errorf("contract_version = %q，期望 1.1.0（SINGING/DUET 落地后的版本）", r.ContractVersion)
	}
	// 计数与 contracts/services.json 同步：v1.1.0 加了 svc.singing 与
	// converted_audio_mouth / singing_audio 两条主题；svc.api 于 P1-6 补录
	// （2026-10-22）后共 13 服务。曾经这里停在 11/12，契约演进后没跟上，
	// 于是测试把"正确的注册表"判成错的。
	if len(r.Services) != 13 {
		t.Errorf("服务数 = %d，期望 13", len(r.Services))
	}
	if len(r.Topics) != 9 {
		t.Errorf("主题数 = %d，期望 9", len(r.Topics))
	}
	if r.ClockAuthority() != "svc.sync" {
		t.Errorf("主时钟 = %q，期望 svc.sync", r.ClockAuthority())
	}
	if len(r.ByTier("model")) != 5 {
		t.Errorf("模型面服务数 = %d，期望 5", len(r.ByTier("model")))
	}
}

func TestTopicsMatchQueueSizes(t *testing.T) {
	r, err := Load(registryPath)
	if err != nil {
		t.Fatal(err)
	}
	if len(r.Topics) != len(expectedCapacities) {
		t.Fatalf("主题数 = %d，期望 %d", len(r.Topics), len(expectedCapacities))
	}
	for name, cap := range expectedCapacities {
		tp, ok := r.Topic(name)
		if !ok {
			t.Errorf("缺少主题 %s", name)
			continue
		}
		if tp.Capacity != cap {
			t.Errorf("%s 容量 = %d，期望 %d", name, tp.Capacity, cap)
		}
		if tp.Policy != "drop_oldest" {
			t.Errorf("%s policy = %q，期望 drop_oldest", name, tp.Policy)
		}
		if tp.Blocking == nil || *tp.Blocking {
			t.Errorf("%s blocking 必须显式 false", name)
		}
	}
}

func TestClockAuthorityIsUnique(t *testing.T) {
	r, err := Load(registryPath)
	if err != nil {
		t.Fatal(err)
	}
	count := 0
	for _, s := range r.Services {
		if s.ClockAuthority {
			count++
			if s.ID != r.Clock.Authority {
				t.Errorf("clock_authority 标注在 %s，但 clock.authority=%s", s.ID, r.Clock.Authority)
			}
		}
	}
	if count != 1 {
		t.Fatalf("clock_authority 数量 = %d，期望 1", count)
	}
}

func TestFlaggedTopicsAreModeSafe(t *testing.T) {
	r, err := Load(registryPath)
	if err != nil {
		t.Fatal(err)
	}
	// 双生产者冲突的机器化检查：同一 mode 下不得有两个生产者
	for _, name := range []string{"swapped_frames", "converted_audio", "raw_frames", "raw_audio"} {
		tp, ok := r.Topic(name)
		if !ok {
			t.Fatalf("缺少主题 %s", name)
		}
		owner := map[string]string{}
		for _, e := range tp.Producers {
			for _, m := range e.Modes {
				if prev, dup := owner[m]; dup {
					t.Errorf("%s 在 mode=%s 下有并发生产者 %s/%s", name, m, prev, e.Service)
				}
				owner[m] = e.Service
			}
		}
		if len(intersect(unionModes(tp.Producers), unionModes(tp.Consumers))) == 0 {
			t.Errorf("%s 存在恒死的模式组合", name)
		}
	}
}

func TestTopicsOf(t *testing.T) {
	r, err := Load(registryPath)
	if err != nil {
		t.Fatal(err)
	}
	got := r.TopicsOf("svc.sync")
	// singing_audio 是 DUET/SINGING 的第二路音频（分身唱），由 sync 消费后混音出口
	want := []string{"swapped_frames", "video_ready", "converted_audio",
		"singing_audio", "audio_ready", "audio_clock"}
	if strings.Join(got, ",") != strings.Join(want, ",") {
		t.Errorf("svc.sync 参与的主题 = %v，期望 %v", got, want)
	}
}

// ---------------------------------------------------------------- 负向

func TestInvalidRegistryIsRejected(t *testing.T) {
	cases := []struct {
		name   string
		mutate func(*Registry)
		want   string
	}{
		{"重复服务 id", func(r *Registry) { r.Services = append(r.Services, r.Services[0]) }, "service id 重复"},
		{"同模式并发双写", func(r *Registry) {
			i := topicIdx(t, r, "swapped_frames")
			r.Topics[i].Producers[1].Modes = []string{"mirror"}
		}, "同时是生产者"},
		{"恒死主题", func(r *Registry) {
			i := topicIdx(t, r, "audio_clock")
			r.Topics[i].Producers[0].Modes = []string{"mirror"}
			r.Topics[i].Consumers[0].Modes = []string{"avatar"}
		}, "同时在场"},
		{"载荷缺时钟", func(r *Registry) { r.Payloads["VideoPacket"] = Payload{PTS: ""} }, "pts"},
		{"blocking 为真", func(r *Registry) {
			i := topicIdx(t, r, "raw_frames")
			r.Topics[i].Blocking = boolPtr(true)
		}, "blocking 必须显式写 false"},
		{"blocking 缺省", func(r *Registry) {
			i := topicIdx(t, r, "raw_frames")
			r.Topics[i].Blocking = nil
		}, "blocking 必须显式写 false"},
		{"容量为零", func(r *Registry) {
			i := topicIdx(t, r, "raw_frames")
			r.Topics[i].Capacity = 0
		}, "capacity 必须是不小于 1"},
		{"无主时钟", func(r *Registry) {
			for i := range r.Services {
				r.Services[i].ClockAuthority = false
			}
		}, "clock_authority 必须唯一"},
		{"缺少必需命令", func(r *Registry) {
			var kept []Command
			for _, c := range r.Commands {
				if c.Name != "set_mode" {
					kept = append(kept, c)
				}
			}
			r.Commands = kept
		}, "缺少必需命令"},
		{"未知传输", func(r *Registry) {
			i := topicIdx(t, r, "video_ready")
			r.Topics[i].Transport = "carrier-pigeon"
		}, "未定义"},
		{"边模式超出服务声明", func(r *Registry) {
			i := topicIdx(t, r, "audio_clock")
			r.Topics[i].Consumers[0].Modes = []string{"mirror"}
		}, "超出其声明的"},
		{"模型面标为 fatal", func(r *Registry) {
			for i := range r.Services {
				if r.Services[i].ID == "svc.avatar" {
					r.Services[i].Failure = "fatal"
				}
			}
		}, "必须可降级"},
		{"命令缺 effect", func(r *Registry) { r.Commands[0].Effect = "" }, "缺少 effect"},
	}

	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			r := loadRaw(t)
			tc.mutate(r)
			err := r.Validate()
			if err == nil {
				t.Fatalf("非法注册表未被拒绝")
			}
			if !strings.Contains(err.Error(), tc.want) {
				t.Fatalf("期望报错包含 %q，实际:\n%v", tc.want, err)
			}
		})
	}
}

func TestErrorListsAllProblems(t *testing.T) {
	r := loadRaw(t)
	i := topicIdx(t, r, "raw_frames")
	r.Topics[i].Capacity = 0
	r.Topics[i].Blocking = boolPtr(true)

	err := r.Validate()
	if err == nil {
		t.Fatal("应报错")
	}
	msg := err.Error()
	if !strings.Contains(msg, "capacity 必须是") || !strings.Contains(msg, "blocking 必须显式写 false") {
		t.Fatalf("应一次列出全部问题，实际:\n%v", msg)
	}
}

func TestLoadMissingFile(t *testing.T) {
	if _, err := Load("no-such-registry.json"); err == nil {
		t.Fatal("文件缺失时必须报错")
	}
}

func TestLoadRejectsBadJSON(t *testing.T) {
	f, err := os.CreateTemp(t.TempDir(), "*.json")
	if err != nil {
		t.Fatal(err)
	}
	if _, err := f.WriteString("{ not json"); err != nil {
		t.Fatal(err)
	}
	f.Close()
	if _, err := Load(f.Name()); err == nil {
		t.Fatal("非法 JSON 必须报错")
	}
}
