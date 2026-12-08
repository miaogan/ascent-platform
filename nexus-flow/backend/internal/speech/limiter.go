package speech

import (
	"context"
	"errors"
	"sync"
	"time"
)

var ErrQueueFull = errors.New("speech queue is full")

type waiter struct {
	ready chan struct{}
}

// Governor bounds service concurrency and pending work. The queue is deliberately
// process-local: a speech service replica is the capacity unit and each model
// worker owns its own GPU queue. High-priority requests are dispatched first.
type Governor struct {
	mu         sync.Mutex
	active     int
	maxActive  int
	maxPending int
	high       []*waiter
	normal     []*waiter
}

func NewGovernor(maxActive, maxPending int) *Governor {
	if maxActive <= 0 {
		maxActive = 1
	}
	if maxPending < 0 {
		maxPending = 0
	}
	return &Governor{maxActive: maxActive, maxPending: maxPending}
}

// Acquire waits for capacity. queueWait excludes provider inference time.
func (g *Governor) Acquire(
	ctx context.Context, priority string,
) (queueWait time.Duration, release func(), err error) {
	started := time.Now()
	g.mu.Lock()
	if g.active < g.maxActive && len(g.high)+len(g.normal) == 0 {
		g.active++
		g.mu.Unlock()
		return 0, g.releaseFunc(), nil
	}
	if len(g.high)+len(g.normal) >= g.maxPending {
		g.mu.Unlock()
		return 0, nil, ErrQueueFull
	}
	w := &waiter{ready: make(chan struct{})}
	if priority == PriorityHigh {
		g.high = append(g.high, w)
	} else {
		g.normal = append(g.normal, w)
	}
	g.mu.Unlock()

	select {
	case <-w.ready:
		return time.Since(started), g.releaseFunc(), nil
	case <-ctx.Done():
		g.mu.Lock()
		g.removeLocked(w)
		g.dispatchLocked()
		g.mu.Unlock()
		return 0, nil, ctx.Err()
	}
}

func (g *Governor) releaseFunc() func() {
	var once sync.Once
	return func() {
		once.Do(func() {
			g.mu.Lock()
			g.active--
			g.dispatchLocked()
			g.mu.Unlock()
		})
	}
}

func (g *Governor) removeLocked(target *waiter) {
	for i, w := range g.high {
		if w == target {
			g.high = append(g.high[:i], g.high[i+1:]...)
			return
		}
	}
	for i, w := range g.normal {
		if w == target {
			g.normal = append(g.normal[:i], g.normal[i+1:]...)
			return
		}
	}
}

func (g *Governor) dispatchLocked() {
	for g.active < g.maxActive {
		var w *waiter
		if len(g.high) > 0 {
			w = g.high[0]
			g.high = g.high[1:]
		} else if len(g.normal) > 0 {
			w = g.normal[0]
			g.normal = g.normal[1:]
		} else {
			return
		}
		g.active++
		close(w.ready)
	}
}

func (g *Governor) Snapshot() (active, pending int) {
	g.mu.Lock()
	defer g.mu.Unlock()
	return g.active, len(g.high) + len(g.normal)
}
