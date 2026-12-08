// Package asset persists tenant-scoped binary resources used by platform
// capabilities. Assets separate opaque IDs from object-store keys so application
// payloads and workflow context never need base64 media.
package asset

import (
	"context"
	"errors"
	"time"
)

const (
	KindAudioInput         = "audio_input"
	KindAudioOutput        = "audio_output"
	KindVoiceModelArtifact = "voice_model_artifact"
)

var ErrNotFound = errors.New("asset not found")

// Asset is one immutable object owned by a tenant. OwnerID records the caller
// that created it; reads are tenant-scoped so workflows can pass outputs to
// another authorized application in the same tenant.
type Asset struct {
	ID          string    `json:"asset_id"`
	TenantID    string    `json:"tenant_id"`
	OwnerID     string    `json:"owner_id"`
	Kind        string    `json:"kind"`
	FileName    string    `json:"file_name"`
	ContentType string    `json:"content_type"`
	SizeBytes   int64     `json:"size_bytes"`
	SHA256      string    `json:"sha256"`
	ObjectKey   string    `json:"-"`
	CreatedAt   time.Time `json:"created_at"`
}

// Store is the metadata boundary shared by every gateway and speech-service
// replica. Object bytes live in the configured ObjectStore.
type Store interface {
	Create(ctx context.Context, a Asset) (Asset, error)
	Get(ctx context.Context, tenantID, id string) (Asset, error)
	Delete(ctx context.Context, tenantID, id string) error
	Close() error
}

// NewStore selects the metadata backend: memory for explicit single-process
// development, PostgreSQL for shared deployments.
func NewStore(driver, dsn string) (Store, error) {
	switch driver {
	case "", "memory":
		return NewMemoryStore(), nil
	case "postgres":
		ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
		defer cancel()
		return NewPostgresStore(ctx, dsn)
	default:
		return nil, &ConfigError{Driver: driver}
	}
}

type ConfigError struct{ Driver string }

func (e *ConfigError) Error() string { return "unsupported asset driver: " + e.Driver }
