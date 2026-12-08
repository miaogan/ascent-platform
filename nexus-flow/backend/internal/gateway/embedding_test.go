package gateway

import (
	"bytes"
	"encoding/json"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"testing"

	"github.com/gin-gonic/gin"
	"github.com/nexusflow/nexusflow/backend/internal/tenant"
)

func TestEmbeddingsProxyUsesAuthenticatedGatewayRoute(t *testing.T) {
	var receivedPath string
	var receivedBody map[string]any
	upstream := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		receivedPath = r.URL.Path
		if err := json.NewDecoder(r.Body).Decode(&receivedBody); err != nil {
			t.Fatalf("decode body: %v", err)
		}
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"data":[{"index":0,"embedding":[0.1,0.2]}]}`))
	}))
	defer upstream.Close()

	gin.SetMode(gin.TestMode)
	recorder := httptest.NewRecorder()
	ctx, _ := gin.CreateTestContext(recorder)
	req := httptest.NewRequest(
		http.MethodPost,
		"/v1/embeddings",
		bytes.NewReader([]byte(`{"model":"embedding-model","input":["hello"]}`)),
	)
	ctx.Request = req.WithContext(tenant.With(req.Context(), tenant.Principal{
		TenantID:    "code_learning",
		UserID:      "user-1",
		Permissions: []string{"search:use"},
	}))

	logger := slog.New(slog.NewTextHandler(io.Discard, nil))
	g := New(
		nil, nil, nil, nil, logger, "test-secret", false,
		WithLLMGateway(upstream.URL, "service-token"),
		WithEmbeddings(upstream.URL+"/v1", "embedding-key", "embedding-model"),
	)
	g.embeddings(ctx)

	if recorder.Code != http.StatusOK {
		t.Fatalf("status = %d, body = %s", recorder.Code, recorder.Body.String())
	}
	if receivedPath != "/v1/embeddings" {
		t.Fatalf("path = %q", receivedPath)
	}
	if receivedBody["model"] != "embedding-model" {
		t.Fatalf("body = %+v", receivedBody)
	}
}
