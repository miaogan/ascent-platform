// Package contracts 加载并校验服务契约注册表（contracts/services.json）。
//
// 与 Python 侧 libs/contracts.py 做**等价**校验：两侧必须拒绝同一批非法注册表，
// 契约才真正算"跨语言"。任何一侧放水，另一侧的实现就会先漂移。
//
// 只依赖标准库：Go 无内置 YAML，契约注册表刻意选 JSON，避免给编排器引入依赖。
package contracts

import (
	"encoding/json"
	"fmt"
	"os"
	"regexp"
	"sort"
	"strings"
)

var (
	semverRe      = regexp.MustCompile(`^\d+\.\d+\.\d+$`)
	knownLangs    = set("python", "go")
	// 与 Python 侧 libs/contracts.py:KNOWN_MODES 保持一致。
	// 曾经这里是 set("mirror", "avatar")，services.json 升到 v1.1.0 加了
	// SINGING / DUET 后只改了 Python 侧，Go 侧没跟上 —— 于是整个契约门禁
	// 把 singing/duet 判为"未知 mode"，ldtflow 直接拒绝启动（31 条报错）。
	// 讽刺的是这一层的存在意义就是"防两侧漂移"。
	knownModes    = set("mirror", "avatar", "singing", "duet")
	knownTiers    = set("control", "data", "model")
	knownPolicy   = set("drop_oldest")
	failureKinds  = set("fatal", "degrade_video", "degrade_audio")
	// mp_queue 是 shm 落地前的现状实现（ndarray 经 mp.Queue pickle），同样带帧数据。
	// 与 Python 侧 libs/contracts.py 的 PTS_TRANSPORTS 保持一致。
	ptsTransports = set("shm", "mp_queue", "grpc-stream")
	// 控制面必须支持的最小命令集，与 Python 侧 REQUIRED_COMMANDS 一致
	// （漏一个就意味着控制面缺能力，而测试只在这里能发现）。
	requiredCommands = set("start", "stop", "set_mode", "set_profile", "set_model",
		"set_pitch", "set_buffer", "mute", "submit_song", "stop_song", "set_singing_engine")
)

func set(items ...string) map[string]bool {
	m := make(map[string]bool, len(items))
	for _, it := range items {
		m[it] = true
	}
	return m
}

// Edge 是主题的一端：哪个服务、在哪些模式下参与。
type Edge struct {
	Service string   `json:"service"`
	Modes   []string `json:"modes"`
}

// Topic 是一条服务间通道（对应 Python 侧的 LatestQueue / 共享值）。
type Topic struct {
	Name      string `json:"name"`
	Capacity  int    `json:"capacity"`
	Policy    string `json:"policy"`
	Blocking  *bool  `json:"blocking"` // 指针：必须显式写 false，缺省视为违规
	Transport string `json:"transport"`
	Payload   string `json:"payload"`
	Producers []Edge `json:"producers"`
	Consumers []Edge `json:"consumers"`
}

// Service 是一个可独立部署/独立失败的服务。
type Service struct {
	ID             string   `json:"id"`
	Title          string   `json:"title"`
	Impl           string   `json:"impl"`
	Lang           string   `json:"lang"`
	TargetLang     string   `json:"target_lang"`
	Tier           string   `json:"tier"`
	Modes          []string `json:"modes"`
	Failure        string   `json:"failure"`
	ClockAuthority bool     `json:"clock_authority"`
	Transitional   bool     `json:"transitional"`
	Note           string   `json:"note"`
}

// Command 是控制面命令。
type Command struct {
	Name   string            `json:"name"`
	Params map[string]string `json:"params"`
	Effect string            `json:"effect"`
}

type Payload struct {
	PTS    string   `json:"pts"`
	Ref    string   `json:"ref"`
	Fields []string `json:"fields"`
}

type Clock struct {
	Field     string `json:"field"`
	Source    string `json:"source"`
	API       string `json:"api"`
	Authority string `json:"authority"`
	Rule      string `json:"rule"`
}

// Registry 是契约注册表的完整视图。
type Registry struct {
	ContractVersion string             `json:"contract_version"`
	Clock           Clock              `json:"clock"`
	Transports      map[string]any     `json:"transports"`
	Payloads        map[string]Payload `json:"payloads"`
	Degradation     map[string]string  `json:"degradation"`
	Services        []Service          `json:"services"`
	Topics          []Topic            `json:"topics"`
	Commands        []Command          `json:"commands"`

	servicesByID map[string]Service
	topicsByName map[string]Topic
}

// Load 读取并校验注册表；任一条不合法即返回错误。
func Load(path string) (*Registry, error) {
	b, err := os.ReadFile(path)
	if err != nil {
		return nil, fmt.Errorf("读取契约注册表失败 %s: %w", path, err)
	}
	var r Registry
	if err := json.Unmarshal(b, &r); err != nil {
		return nil, fmt.Errorf("契约注册表不是合法 JSON %s: %w", path, err)
	}
	if err := r.Validate(); err != nil {
		return nil, err
	}
	return &r, nil
}

// Validate 一次性列出全部问题，而不是遇到第一条就返回。
func (r *Registry) Validate() error {
	var errs []string
	bad := func(format string, a ...any) { errs = append(errs, fmt.Sprintf(format, a...)) }

	// -- 头部 ------------------------------------------------------------
	if !semverRe.MatchString(r.ContractVersion) {
		bad("contract_version 必须是 semver，当前 %q", r.ContractVersion)
	}
	if len(r.Transports) == 0 {
		bad("transports 不能为空")
	}
	if len(r.Payloads) == 0 {
		bad("payloads 不能为空")
	}
	for _, name := range sortedKeys(r.Payloads) {
		if r.Payloads[name].PTS == "" {
			bad("payload %s 必须声明 pts 字段", name)
		}
	}
	if len(r.Degradation) == 0 {
		bad("degradation 不能为空")
	}
	for _, pair := range []struct{ key, val string }{
		{"field", r.Clock.Field}, {"api", r.Clock.API},
		{"authority", r.Clock.Authority}, {"rule", r.Clock.Rule},
	} {
		if pair.val == "" {
			bad("clock.%s 缺失", pair.key)
		}
	}

	// -- 服务 ------------------------------------------------------------
	r.servicesByID = make(map[string]Service, len(r.Services))
	for _, s := range r.Services {
		if s.ID == "" {
			bad("service 缺少 id")
			continue
		}
		if _, dup := r.servicesByID[s.ID]; dup {
			bad("service id 重复: %s", s.ID)
			continue
		}
		r.servicesByID[s.ID] = s
	}

	svcIDs := sortedKeys(r.servicesByID)
	for _, id := range svcIDs {
		s := r.servicesByID[id]
		switch {
		case len(s.Modes) == 0:
			bad("%s: modes 不能为空", id)
		case !subset(s.Modes, knownModes):
			bad("%s: modes 含未知值 %v", id, diff(s.Modes, knownModes))
		}
		if !knownLangs[s.Lang] {
			bad("%s: lang=%q 不在 %v", id, s.Lang, sortedKeys(knownLangs))
		}
		if !knownLangs[s.TargetLang] {
			bad("%s: target_lang=%q 不在 %v", id, s.TargetLang, sortedKeys(knownLangs))
		}
		if !knownTiers[s.Tier] {
			bad("%s: tier=%q 不在 %v", id, s.Tier, sortedKeys(knownTiers))
		}
		if !failureKinds[s.Failure] {
			bad("%s: failure=%q 不在 %v", id, s.Failure, sortedKeys(failureKinds))
		}
		if s.Impl == "" {
			bad("%s: impl 不能为空", id)
		}
		// 失败策略与层级挂钩：数据/控制面 fatal，模型面必须可降级
		if s.Tier == "model" {
			if !strings.HasPrefix(s.Failure, "degrade") {
				bad("%s: tier=model 必须可降级（failure 以 degrade 开头），当前 %q", id, s.Failure)
			}
		} else if s.Tier != "" && s.Failure != "fatal" {
			bad("%s: tier=%s 的失败策略必须是 fatal，当前 %q", id, s.Tier, s.Failure)
		}
		if s.Failure != "" {
			if _, ok := r.Degradation[s.Failure]; !ok {
				bad("%s: failure=%s 未在 degradation 中定义", id, s.Failure)
			}
		}
	}

	var authorities []string
	for _, id := range svcIDs {
		if r.servicesByID[id].ClockAuthority {
			authorities = append(authorities, id)
		}
	}
	switch {
	case len(authorities) != 1:
		bad("clock_authority 必须唯一，当前为 %v", authorities)
	case r.Clock.Authority != "" && authorities[0] != r.Clock.Authority:
		bad("clock.authority=%s 与标注的 %s 不一致", r.Clock.Authority, authorities[0])
	}

	// -- 主题 ------------------------------------------------------------
	r.topicsByName = make(map[string]Topic, len(r.Topics))
	for _, t := range r.Topics {
		if t.Name == "" {
			bad("topic 缺少 name")
			continue
		}
		if _, dup := r.topicsByName[t.Name]; dup {
			bad("topic name 重复: %s", t.Name)
			continue
		}
		r.topicsByName[t.Name] = t
	}

	for _, name := range sortedKeys(r.topicsByName) {
		t := r.topicsByName[name]
		if t.Capacity < 1 {
			bad("%s: capacity 必须是不小于 1 的整数，当前 %d", name, t.Capacity)
		}
		if !knownPolicy[t.Policy] {
			bad("%s: policy 必须是 %v（满了丢最旧）", name, sortedKeys(knownPolicy))
		}
		if t.Blocking == nil || *t.Blocking {
			bad("%s: blocking 必须显式写 false（put 永不阻塞）", name)
		}
		if _, ok := r.Transports[t.Transport]; !ok {
			bad("%s: transport=%q 未定义", name, t.Transport)
		}
		if _, ok := r.Payloads[t.Payload]; !ok {
			bad("%s: payload=%q 未定义", name, t.Payload)
		}
		if len(t.Producers) == 0 {
			bad("%s: 至少需要一个 producer", name)
		}
		if len(t.Consumers) == 0 {
			bad("%s: 至少需要一个 consumer", name)
		}

		for _, side := range []struct {
			key   string
			edges []Edge
		}{{"producers", t.Producers}, {"consumers", t.Consumers}} {
			for _, e := range side.edges {
				svc, ok := r.servicesByID[e.Service]
				if !ok {
					bad("%s/%s: 引用了未定义的服务 %q", name, side.key, e.Service)
					continue
				}
				switch {
				case len(e.Modes) == 0:
					bad("%s/%s: %s 的 modes 不能为空", name, side.key, e.Service)
				case !subset(e.Modes, knownModes):
					bad("%s/%s: %s 的 modes 含未知值 %v", name, side.key, e.Service, diff(e.Modes, knownModes))
				}
				if !subset(e.Modes, setOf(svc.Modes)) {
					bad("%s/%s: %s 在此的模式 %v 超出其声明的 %v", name, side.key, e.Service, e.Modes, svc.Modes)
				}
			}
		}

		// 同一 mode 下不允许两个生产者：真并发双写需要显式策略
		owner := map[string]string{}
		for _, e := range t.Producers {
			for _, m := range e.Modes {
				if prev, ok := owner[m]; ok && prev != e.Service {
					bad("%s: mode=%s 下 %s 与 %s 同时是生产者，存在并发双写（需改用模式互斥或显式分片）",
						name, m, prev, e.Service)
				}
				owner[m] = e.Service
			}
		}
		if len(intersect(unionModes(t.Producers), unionModes(t.Consumers))) == 0 {
			bad("%s: 不存在任何 mode 让产销同时在场（恒死主题）", name)
		}
		if ptsTransports[t.Transport] && r.Payloads[t.Payload].PTS != "pts_ns" {
			bad("%s: transport=%s 的载荷 %s 必须带 pts_ns", name, t.Transport, t.Payload)
		}
	}

	// -- 数据面/模型面服务必须真正参与某条主题 ---------------------------
	for _, id := range svcIDs {
		s := r.servicesByID[id]
		if s.Tier != "data" && s.Tier != "model" {
			continue
		}
		if len(r.topicsOfLocked(id)) == 0 {
			bad("%s: tier=%s 却未参与任何主题（孤儿服务）", id, s.Tier)
		}
	}

	// -- 命令 ------------------------------------------------------------
	cmds := map[string]bool{}
	for _, c := range r.Commands {
		if c.Name == "" {
			bad("command 缺少 name")
			continue
		}
		cmds[c.Name] = true
		if c.Effect == "" {
			bad("command %s: 缺少 effect（必须写明副作用）", c.Name)
		}
		for _, p := range sortedKeys(c.Params) {
			if c.Params[p] == "" {
				bad("command %s: 参数 %s 缺少类型", c.Name, p)
			}
		}
	}
	for _, req := range sortedKeys(requiredCommands) {
		if !cmds[req] {
			bad("commands 缺少必需命令 %s", req)
		}
	}

	if len(errs) > 0 {
		return fmt.Errorf("契约注册表校验失败:\n  - %s", strings.Join(errs, "\n  - "))
	}
	return nil
}

// -- 访问器 -------------------------------------------------------------

// ClockAuthority 返回唯一的主时钟服务 id。
func (r *Registry) ClockAuthority() string { return r.Clock.Authority }

// Topic 按名取主题。
func (r *Registry) Topic(name string) (Topic, bool) {
	t, ok := r.topicsByName[name]
	return t, ok
}

// Service 按 id 取服务。
func (r *Registry) Service(id string) (Service, bool) {
	s, ok := r.servicesByID[id]
	return s, ok
}

// ByTier 返回某层级的全部服务，按 id 排序。
func (r *Registry) ByTier(tier string) []Service {
	out := []Service{}
	for _, id := range sortedKeys(r.servicesByID) {
		if r.servicesByID[id].Tier == tier {
			out = append(out, r.servicesByID[id])
		}
	}
	return out
}

// TopicsOf 返回某服务参与的全部主题名（按注册表顺序）。
func (r *Registry) TopicsOf(serviceID string) []string {
	var out []string
	for _, t := range r.Topics {
		for _, e := range append(append([]Edge{}, t.Producers...), t.Consumers...) {
			if e.Service == serviceID {
				out = append(out, t.Name)
				break
			}
		}
	}
	return out
}

// topicsOfLocked 与 TopicsOf 同义，但在 Validate 内部用（避免依赖已排序切片）。
func (r *Registry) topicsOfLocked(serviceID string) []string {
	var out []string
	for name, t := range r.topicsByName {
		for _, e := range append(append([]Edge{}, t.Producers...), t.Consumers...) {
			if e.Service == serviceID {
				out = append(out, name)
				break
			}
		}
	}
	return out
}

// -- 集合小工具 ---------------------------------------------------------

func setOf(items []string) map[string]bool {
	m := make(map[string]bool, len(items))
	for _, it := range items {
		m[it] = true
	}
	return m
}

func subset(items []string, allowed map[string]bool) bool {
	for _, it := range items {
		if !allowed[it] {
			return false
		}
	}
	return true
}

func diff(items []string, allowed map[string]bool) []string {
	var out []string
	for _, it := range items {
		if !allowed[it] {
			out = append(out, it)
		}
	}
	sort.Strings(out)
	return out
}

func unionModes(edges []Edge) map[string]bool {
	m := map[string]bool{}
	for _, e := range edges {
		for _, mode := range e.Modes {
			m[mode] = true
		}
	}
	return m
}

func intersect(a, b map[string]bool) map[string]bool {
	m := map[string]bool{}
	for k := range a {
		if b[k] {
			m[k] = true
		}
	}
	return m
}

// sortedKeys 对 map[string]V 按键排序，保证报错信息稳定可比。
func sortedKeys[V any](m map[string]V) []string {
	out := make([]string, 0, len(m))
	for k := range m {
		out = append(out, k)
	}
	sort.Strings(out)
	return out
}
