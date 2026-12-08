package asset

import (
	"bytes"
	"context"
	"io"
	"testing"

	"github.com/nexusflow/nexusflow/backend/internal/store"
)

type memoryObjects struct {
	objects map[string][]byte
}

func (m *memoryObjects) Put(_ context.Context, key string, r io.Reader, _ int64, _ string) error {
	data, err := io.ReadAll(r)
	if err != nil {
		return err
	}
	m.objects[key] = data
	return nil
}

func (m *memoryObjects) Get(_ context.Context, key string) (io.ReadCloser, error) {
	return io.NopCloser(bytes.NewReader(m.objects[key])), nil
}

func (m *memoryObjects) Delete(_ context.Context, key string) error {
	delete(m.objects, key)
	return nil
}

func (m *memoryObjects) URL(key string) string { return "memory://" + key }

var _ store.ObjectStore = (*memoryObjects)(nil)

func TestCreateAudioStoresMetadataAndObject(t *testing.T) {
	objects := &memoryObjects{objects: map[string][]byte{}}
	assets := NewMemoryStore()
	wav := append([]byte("RIFF\x00\x00\x00\x00WAVE"), []byte("payload")...)
	saved, err := CreateAudio(context.Background(), assets, objects, Asset{
		TenantID: "t1", OwnerID: "u1", Kind: KindAudioInput,
		FileName: "../voice.wav", ContentType: "audio/wav",
	}, wav)
	if err != nil {
		t.Fatalf("create asset: %v", err)
	}
	if saved.ID == "" || saved.ObjectKey == "" || saved.SizeBytes != int64(len(wav)) {
		t.Fatalf("saved = %+v", saved)
	}
	if saved.FileName != "voice.wav" {
		t.Fatalf("file name = %q", saved.FileName)
	}
	if _, ok := objects.objects[saved.ObjectKey]; !ok {
		t.Fatalf("object %q not stored", saved.ObjectKey)
	}
	if _, err := assets.Get(context.Background(), "t2", saved.ID); err != ErrNotFound {
		t.Fatalf("cross-tenant get error = %v", err)
	}
}

func TestSniffAudioRejectsNonAudio(t *testing.T) {
	if _, ok := SniffAudio([]byte("hello world"), "voice.mp3"); ok {
		t.Fatal("plain text must not be accepted as audio")
	}
	if contentType, ok := SniffAudio([]byte("fLaCdata"), "voice.bin"); !ok || contentType != "audio/flac" {
		t.Fatalf("flac sniff = %q %v", contentType, ok)
	}
}

func TestCreateArtifactStreamsStableModelAsset(t *testing.T) {
	objects := &memoryObjects{objects: map[string][]byte{}}
	assets := NewMemoryStore()
	payload := bytes.Repeat([]byte("lora-bundle"), 128)
	saved, err := CreateArtifact(
		context.Background(), assets, objects, Asset{
			TenantID: "t1", OwnerID: "u1", Kind: KindVoiceModelArtifact,
			FileName: "../speaker.safetensors", ContentType: "application/octet-stream",
		}, bytes.NewReader(payload), int64(len(payload)),
	)
	if err != nil {
		t.Fatalf("create artifact: %v", err)
	}
	if saved.ID == "" || saved.FileName != "speaker.safetensors" ||
		saved.SizeBytes != int64(len(payload)) || saved.SHA256 == "" {
		t.Fatalf("saved artifact = %+v", saved)
	}
	if !bytes.Equal(objects.objects[saved.ObjectKey], payload) {
		t.Fatal("streamed artifact body changed")
	}
	if _, err := assets.Get(context.Background(), "t2", saved.ID); err != ErrNotFound {
		t.Fatalf("cross-tenant artifact get error = %v", err)
	}
}
