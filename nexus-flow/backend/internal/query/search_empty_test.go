package query

import (
	"context"
	"errors"
	"io"
	"log/slog"
	"testing"
)

type failingRetriever struct{}

func (failingRetriever) Name() string { return "vector" }

func (failingRetriever) Retrieve(context.Context, string, int, map[string]string) ([]Chunk, error) {
	return nil, errors.New("qdrant down")
}

type failingNamedRetriever struct{ name string }

func (r failingNamedRetriever) Name() string { return r.name }

func (failingNamedRetriever) Retrieve(context.Context, string, int, map[string]string) ([]Chunk, error) {
	return nil, errors.New("route down")
}

type fixedRetriever struct{ chunks []Chunk }

func (fixedRetriever) Name() string { return "vector" }

func (r fixedRetriever) Retrieve(context.Context, string, int, map[string]string) ([]Chunk, error) {
	return r.chunks, nil
}

type failingReranker struct{}

func (failingReranker) Rerank(context.Context, string, []Chunk, int) ([]Chunk, error) {
	return nil, errors.New("rerank down")
}

func emptyEngine() *Engine {
	logger := slog.New(slog.NewTextHandler(io.Discard, nil))
	engine := NewEngine(logger, nil)
	engine.Register(NewMemoryRetriever("vector", NewDocStore()))
	return engine
}

func TestSearchReturnsEmptyWhenRoutesSucceed(t *testing.T) {
	engine := emptyEngine()

	result, err := engine.Search(context.Background(), SearchOptions{
		Query:  "anything",
		Routes: []Route{{Type: "vector", TopK: 5}},
	})
	if err != nil {
		t.Fatalf("search on an empty KB must not fail: %v", err)
	}
	if len(result.Chunks) != 0 || result.RecallCount != 0 {
		t.Fatalf("result = %+v, want empty chunks", result)
	}
}

func TestSearchFailsWhenEveryRouteErrors(t *testing.T) {
	logger := slog.New(slog.NewTextHandler(io.Discard, nil))
	engine := NewEngine(logger, nil)
	engine.Register(failingRetriever{})

	if _, err := engine.Search(context.Background(), SearchOptions{
		Query:  "anything",
		Routes: []Route{{Type: "vector", TopK: 5}},
	}); !errors.Is(err, ErrNoRecall) {
		t.Fatalf("err = %v, want ErrNoRecall", err)
	}
}

func TestSearchFailsWhenOneRouteErrors(t *testing.T) {
	logger := slog.New(slog.NewTextHandler(io.Discard, nil))
	engine := NewEngine(logger, nil)
	engine.Register(NewMemoryRetriever("vector", NewDocStore()))
	engine.Register(failingNamedRetriever{name: "bm25"})

	if _, err := engine.Search(context.Background(), SearchOptions{
		Query: "anything",
		Routes: []Route{
			{Type: "vector", TopK: 5},
			{Type: "bm25", TopK: 5},
		},
	}); !errors.Is(err, ErrNoRecall) {
		t.Fatalf("err = %v, want ErrNoRecall", err)
	}
}

func TestSearchFailsForUnknownRoute(t *testing.T) {
	logger := slog.New(slog.NewTextHandler(io.Discard, nil))
	engine := NewEngine(logger, nil)
	engine.Register(NewMemoryRetriever("vector", NewDocStore()))

	if _, err := engine.Search(context.Background(), SearchOptions{
		Query:  "anything",
		Routes: []Route{{Type: "graph", TopK: 5}},
	}); !errors.Is(err, ErrNoRecall) {
		t.Fatalf("err = %v, want ErrNoRecall", err)
	}
}

func TestSearchFailsWhenRerankErrors(t *testing.T) {
	logger := slog.New(slog.NewTextHandler(io.Discard, nil))
	engine := NewEngine(logger, failingReranker{})
	engine.Register(fixedRetriever{chunks: []Chunk{{ID: "v1", Content: "vector hit"}}})

	if _, err := engine.Search(context.Background(), SearchOptions{
		Query:       "anything",
		Routes:      []Route{{Type: "vector", TopK: 5}},
		RerankModel: "bge",
	}); err == nil || errors.Is(err, ErrNoRecall) {
		t.Fatalf("err = %v, want rerank unavailable", err)
	}
}

func TestSearchFailsWhenRerankIsRequestedButNotConfigured(t *testing.T) {
	logger := slog.New(slog.NewTextHandler(io.Discard, nil))
	engine := NewEngine(logger, nil)
	engine.Register(fixedRetriever{chunks: []Chunk{{ID: "v1", Content: "vector hit"}}})

	if _, err := engine.Search(context.Background(), SearchOptions{
		Query:       "anything",
		Routes:      []Route{{Type: "vector", TopK: 5}},
		RerankModel: "bge",
	}); err == nil || errors.Is(err, ErrNoRecall) {
		t.Fatalf("err = %v, want rerank unavailable", err)
	}
}
