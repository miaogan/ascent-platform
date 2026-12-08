package speech

import (
	"context"
	"sync"
	"testing"
	"time"
)

func TestGovernorRejectsWhenPendingQueueIsFull(t *testing.T) {
	g := NewGovernor(1, 1)
	_, release, err := g.Acquire(context.Background(), PriorityNormal)
	if err != nil {
		t.Fatalf("first acquire: %v", err)
	}
	var wg sync.WaitGroup
	wg.Add(1)
	go func() {
		defer wg.Done()
		_, release2, acquireErr := g.Acquire(context.Background(), PriorityHigh)
		if acquireErr == nil {
			release2()
		}
	}()
	time.Sleep(20 * time.Millisecond)
	if _, _, err := g.Acquire(context.Background(), PriorityNormal); err != ErrQueueFull {
		t.Fatalf("queue-full error = %v", err)
	}
	release()
	wg.Wait()
}

func TestGovernorServesHighPriorityFirst(t *testing.T) {
	g := NewGovernor(1, 4)
	_, release, err := g.Acquire(context.Background(), PriorityNormal)
	if err != nil {
		t.Fatalf("acquire: %v", err)
	}
	order := make(chan string, 2)
	for _, item := range []struct {
		name     string
		priority string
	}{{"normal", PriorityNormal}, {"high", PriorityHigh}} {
		item := item
		go func() {
			_, rel, acquireErr := g.Acquire(context.Background(), item.priority)
			if acquireErr != nil {
				order <- "error"
				return
			}
			order <- item.name
			rel()
		}()
		time.Sleep(10 * time.Millisecond)
	}
	release()
	defer release()
	if first := <-order; first != "high" {
		t.Fatalf("first admitted = %q, want high", first)
	}
}
