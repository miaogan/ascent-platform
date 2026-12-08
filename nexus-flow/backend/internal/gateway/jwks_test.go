package gateway

import (
	"encoding/json"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/nexusflow/nexusflow/backend/internal/tenant"
)

func TestJWKSExposesOnlyPublicKeys(t *testing.T) {
	_, material, err := tenant.GenerateKeyMaterial()
	if err != nil {
		t.Fatalf("generate key: %v", err)
	}
	verifier, err := tenant.NewVerifier([]tenant.KeyMaterial{material})
	if err != nil {
		t.Fatalf("new verifier: %v", err)
	}
	g := New(
		nil, nil, nil, nil,
		slog.New(slog.NewTextHandler(io.Discard, nil)),
		"", false,
		WithTokenVerifier(verifier),
	)
	router := g.Router()
	req := httptest.NewRequest(http.MethodGet, "/.well-known/jwks.json", nil)
	rec := httptest.NewRecorder()
	router.ServeHTTP(rec, req)

	if rec.Code != http.StatusOK {
		t.Fatalf("JWKS status = %d: %s", rec.Code, rec.Body.String())
	}
	if got := rec.Header().Get("Content-Type"); got != "application/jwk-set+json" {
		t.Fatalf("Content-Type = %q", got)
	}
	if strings.Contains(rec.Body.String(), "PRIVATE") {
		t.Fatalf("JWKS exposed private material: %s", rec.Body.String())
	}
	var body struct {
		Keys []map[string]string `json:"keys"`
	}
	if err := json.Unmarshal(rec.Body.Bytes(), &body); err != nil {
		t.Fatalf("decode JWKS: %v", err)
	}
	if len(body.Keys) != 1 || body.Keys[0]["kid"] != material.KID {
		t.Fatalf("unexpected JWKS: %+v", body)
	}
	if _, exists := body.Keys[0]["d"]; exists {
		t.Fatalf("private exponent leaked: %+v", body.Keys[0])
	}
}
