package asset

import (
	"context"
	"errors"
	"fmt"
	"sort"
	"sync"
)

type MemoryStore struct {
	mu     sync.RWMutex
	assets map[string]Asset
}

func NewMemoryStore() *MemoryStore {
	return &MemoryStore{assets: map[string]Asset{}}
}

func (s *MemoryStore) Create(_ context.Context, a Asset) (Asset, error) {
	if a.TenantID == "" || a.ID == "" {
		return Asset{}, errors.New("asset tenant_id and asset_id are required")
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	key := a.TenantID + "\x00" + a.ID
	if _, exists := s.assets[key]; exists {
		return Asset{}, fmt.Errorf("asset %s already exists", a.ID)
	}
	s.assets[key] = a
	return a, nil
}

func (s *MemoryStore) Get(_ context.Context, tenantID, id string) (Asset, error) {
	s.mu.RLock()
	defer s.mu.RUnlock()
	a, ok := s.assets[tenantID+"\x00"+id]
	if !ok {
		return Asset{}, ErrNotFound
	}
	return a, nil
}

func (s *MemoryStore) Delete(_ context.Context, tenantID, id string) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	key := tenantID + "\x00" + id
	if _, ok := s.assets[key]; !ok {
		return ErrNotFound
	}
	delete(s.assets, key)
	return nil
}

func (s *MemoryStore) Close() error { return nil }

func (s *MemoryStore) List(tenantID string) []Asset {
	s.mu.RLock()
	defer s.mu.RUnlock()
	out := make([]Asset, 0)
	for _, a := range s.assets {
		if a.TenantID == tenantID {
			out = append(out, a)
		}
	}
	sort.Slice(out, func(i, j int) bool { return out[i].CreatedAt.Before(out[j].CreatedAt) })
	return out
}
