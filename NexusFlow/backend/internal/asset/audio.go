package asset

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"fmt"
	"io"
	"path/filepath"
	"strings"
	"time"

	"github.com/google/uuid"
	"github.com/nexusflow/nexusflow/backend/internal/store"
)

const MaxAudioBytes = 50 << 20            // 50 MiB per offline audio asset
const MaxVoiceModelBytes = int64(2 << 30) // 2 GiB per voice checkpoint bundle

var audioContentTypes = map[string]string{
	"wav":  "audio/wav",
	"mp3":  "audio/mpeg",
	"m4a":  "audio/mp4",
	"mp4":  "audio/mp4",
	"ogg":  "audio/ogg",
	"opus": "audio/ogg",
	"flac": "audio/flac",
	"webm": "audio/webm",
}

// CreateAudio stores bytes and metadata atomically from the caller's point of
// view: a metadata failure removes the newly written object.
func CreateAudio(
	ctx context.Context, assets Store, objects store.ObjectStore, a Asset, data []byte,
) (Asset, error) {
	if a.TenantID == "" {
		return Asset{}, fmt.Errorf("asset: tenant_id is required")
	}
	if a.Kind != KindAudioInput && a.Kind != KindAudioOutput {
		return Asset{}, fmt.Errorf("asset: unsupported kind %q", a.Kind)
	}
	if len(data) == 0 || int64(len(data)) > MaxAudioBytes {
		return Asset{}, fmt.Errorf("asset: audio must be between 1 byte and %d bytes", MaxAudioBytes)
	}
	if _, ok := audioContentTypes[formatForContentType(a.ContentType)]; !ok {
		return Asset{}, fmt.Errorf("asset: unsupported audio content type %q", a.ContentType)
	}
	if a.ID == "" {
		a.ID = uuid.NewString()
	} else if _, err := uuid.Parse(a.ID); err != nil {
		return Asset{}, fmt.Errorf("asset: invalid asset_id: %w", err)
	}
	if a.FileName == "" {
		a.FileName = "audio." + formatForContentType(a.ContentType)
	}
	a.FileName = audioFileName(a.FileName, a.ContentType)
	a.ObjectKey = fmt.Sprintf("%s/assets/%s/%s", a.TenantID, a.ID, a.FileName)
	a.SizeBytes = int64(len(data))
	sum := sha256.Sum256(data)
	a.SHA256 = hex.EncodeToString(sum[:])
	a.CreatedAt = time.Now().UTC()

	if err := objects.Put(ctx, a.ObjectKey, bytes.NewReader(data), a.SizeBytes, a.ContentType); err != nil {
		return Asset{}, fmt.Errorf("asset: store object: %w", err)
	}
	saved, err := assets.Create(ctx, a)
	if err != nil {
		_ = objects.Delete(context.Background(), a.ObjectKey)
		return Asset{}, err
	}
	return saved, nil
}

// CreateArtifact streams a model/LoRA bundle into object storage and records
// its tenant-scoped metadata. Unlike audio, artifacts may be opaque binary
// formats such as safetensors, tar or zip. Only a stable asset ID crosses the
// product boundary; object keys and host paths never do.
func CreateArtifact(
	ctx context.Context,
	assets Store,
	objects store.ObjectStore,
	a Asset,
	reader io.Reader,
	sizeBytes int64,
) (Asset, error) {
	if a.TenantID == "" {
		return Asset{}, fmt.Errorf("asset: tenant_id is required")
	}
	if a.Kind != KindVoiceModelArtifact {
		return Asset{}, fmt.Errorf("asset: unsupported artifact kind %q", a.Kind)
	}
	if sizeBytes <= 0 || sizeBytes > MaxVoiceModelBytes {
		return Asset{}, fmt.Errorf("asset: artifact must be between 1 byte and %d bytes", MaxVoiceModelBytes)
	}
	if a.ID == "" {
		a.ID = uuid.NewString()
	} else if _, err := uuid.Parse(a.ID); err != nil {
		return Asset{}, fmt.Errorf("asset: invalid asset_id: %w", err)
	}
	if strings.TrimSpace(a.ContentType) == "" {
		a.ContentType = "application/octet-stream"
	}
	if a.FileName == "" {
		a.FileName = "voice-model.bin"
	}
	a.FileName = safeFileName(a.FileName)
	if a.FileName == "" {
		a.FileName = "voice-model.bin"
	}
	a.ObjectKey = fmt.Sprintf("%s/artifacts/%s/%s", a.TenantID, a.ID, a.FileName)
	a.SizeBytes = sizeBytes
	a.CreatedAt = time.Now().UTC()
	hash := sha256.New()
	if err := objects.Put(
		ctx, a.ObjectKey, io.TeeReader(reader, hash), sizeBytes, a.ContentType,
	); err != nil {
		return Asset{}, fmt.Errorf("asset: store artifact: %w", err)
	}
	a.SHA256 = hex.EncodeToString(hash.Sum(nil))
	saved, err := assets.Create(ctx, a)
	if err != nil {
		_ = objects.Delete(context.Background(), a.ObjectKey)
		return Asset{}, err
	}
	return saved, nil
}

// Open resolves tenant metadata before reading the object, preventing callers
// from using arbitrary object keys.
func Open(
	ctx context.Context, assets Store, objects store.ObjectStore, tenantID, id string,
) (Asset, io.ReadCloser, error) {
	a, err := assets.Get(ctx, tenantID, id)
	if err != nil {
		return Asset{}, nil, err
	}
	reader, err := objects.Get(ctx, a.ObjectKey)
	if err != nil {
		return Asset{}, nil, fmt.Errorf("asset: open object: %w", err)
	}
	return a, reader, nil
}

// SniffAudio accepts only the offline formats supported by the first phase.
func SniffAudio(head []byte, _ string) (string, bool) {
	switch {
	case len(head) >= 12 && string(head[:4]) == "RIFF" && string(head[8:12]) == "WAVE":
		return "audio/wav", true
	case len(head) >= 4 && string(head[:4]) == "fLaC":
		return "audio/flac", true
	case len(head) >= 4 && string(head[:4]) == "OggS":
		return "audio/ogg", true
	case len(head) >= 4 && bytes.Equal(head[:4], []byte{0x1a, 0x45, 0xdf, 0xa3}):
		return "audio/webm", true
	case len(head) >= 12 && string(head[4:8]) == "ftyp":
		return "audio/mp4", true
	case len(head) >= 3 && string(head[:3]) == "ID3":
		return "audio/mpeg", true
	case len(head) >= 2 && head[0] == 0xff && head[1]&0xe0 == 0xe0:
		return "audio/mpeg", true
	default:
		return "", false
	}
}

func formatForContentType(contentType string) string {
	contentType = strings.ToLower(strings.TrimSpace(strings.Split(contentType, ";")[0]))
	switch contentType {
	case "audio/wav":
		return "wav"
	case "audio/mpeg":
		return "mp3"
	case "audio/mp4":
		return "m4a"
	case "audio/ogg":
		return "ogg"
	case "audio/flac":
		return "flac"
	case "audio/webm":
		return "webm"
	}
	return ""
}

func ContentTypeForFormat(format string) string {
	return audioContentTypes[strings.TrimPrefix(strings.ToLower(format), ".")]
}

func FormatForContentType(contentType string) string {
	return formatForContentType(contentType)
}

func safeFileName(name string) string {
	base := filepath.Base(strings.ReplaceAll(name, "\\", "/"))
	var b strings.Builder
	for _, r := range base {
		switch {
		case r >= 'a' && r <= 'z', r >= 'A' && r <= 'Z', r >= '0' && r <= '9', r == '.', r == '-', r == '_':
			b.WriteRune(r)
		default:
			b.WriteByte('_')
		}
	}
	out := strings.Trim(b.String(), "._")
	if out == "" {
		return "audio"
	}
	if len(out) > 96 {
		ext := filepath.Ext(out)
		out = out[:96-len(ext)] + ext
	}
	return out
}

func audioFileName(name, contentType string) string {
	name = safeFileName(name)
	canonical := formatForContentType(contentType)
	ext := strings.TrimPrefix(strings.ToLower(filepath.Ext(name)), ".")
	if ext == "" || audioContentTypes[ext] != contentType {
		base := strings.TrimSuffix(name, filepath.Ext(name))
		if base == "" {
			base = "audio"
		}
		name = base + "." + canonical
	}
	return safeFileName(name)
}
