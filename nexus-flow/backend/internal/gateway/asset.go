package gateway

import (
	"errors"
	"io"
	"net/http"
	"os"
	"strings"

	"github.com/gin-gonic/gin"
	"github.com/nexusflow/nexusflow/backend/internal/asset"
	"github.com/nexusflow/nexusflow/backend/internal/speech"
	"github.com/nexusflow/nexusflow/backend/internal/tenant"
)

// uploadAsset stores one audio file under an opaque tenant-scoped asset_id.
// Audio bodies never enter workflow JSON or execution context.
func (g *Gateway) uploadAsset(c *gin.Context) {
	if g.assets == nil {
		c.JSON(http.StatusServiceUnavailable, gin.H{"error": speech.Unavailable(
			"asset storage is not configured")})
		return
	}
	if !strings.HasPrefix(c.GetHeader("Content-Type"), "multipart/form-data") {
		c.JSON(http.StatusBadRequest, gin.H{"error": speech.Invalid("multipart/form-data with file is required")})
		return
	}
	c.Request.Body = http.MaxBytesReader(c.Writer, c.Request.Body, asset.MaxAudioBytes+(1<<20))
	header, err := c.FormFile("file")
	if err != nil {
		c.JSON(http.StatusBadRequest, gin.H{"error": speech.Invalid("file is required")})
		return
	}
	if header.Size <= 0 || header.Size > asset.MaxAudioBytes {
		c.JSON(http.StatusBadRequest, gin.H{"error": speech.Invalid("audio must be between 1 byte and 50 MiB")})
		return
	}
	file, err := header.Open()
	if err != nil {
		c.JSON(http.StatusBadRequest, gin.H{"error": speech.Invalid("audio file could not be read")})
		return
	}
	defer file.Close()
	data, err := io.ReadAll(io.LimitReader(file, asset.MaxAudioBytes+1))
	if err != nil || len(data) == 0 || len(data) > asset.MaxAudioBytes {
		c.JSON(http.StatusBadRequest, gin.H{"error": speech.Invalid("audio file could not be read")})
		return
	}
	contentType, ok := asset.SniffAudio(data, header.Filename)
	if !ok {
		c.JSON(http.StatusUnsupportedMediaType, gin.H{"error": speech.Invalid(
			"unsupported audio format; use wav, mp3, m4a, ogg, flac or webm")})
		return
	}
	p, _ := tenant.From(c.Request.Context())
	saved, err := asset.CreateAudio(c.Request.Context(), g.assets, g.objects, asset.Asset{
		TenantID: p.TenantID, OwnerID: p.UserID, Kind: asset.KindAudioInput,
		FileName: header.Filename, ContentType: contentType,
	}, data)
	if err != nil {
		g.logger.Warn("store audio asset failed", "error", err)
		c.JSON(http.StatusServiceUnavailable, gin.H{"error": speech.Unavailable(
			"audio asset could not be stored")})
		return
	}
	c.JSON(http.StatusCreated, gin.H{
		"asset":        saved,
		"download_url": "/v1/assets/" + saved.ID,
	})
}

func (g *Gateway) getAsset(c *gin.Context) {
	if g.assets == nil {
		c.JSON(http.StatusServiceUnavailable, gin.H{"error": speech.Unavailable("asset storage is not configured")})
		return
	}
	p, _ := tenant.From(c.Request.Context())
	meta, reader, err := asset.Open(c.Request.Context(), g.assets, g.objects, p.TenantID, c.Param("id"))
	if err != nil {
		if errors.Is(err, asset.ErrNotFound) {
			c.JSON(http.StatusNotFound, gin.H{"error": speech.APIError(
				speech.CodeAssetNotFound, "asset not found", false, http.StatusNotFound)})
			return
		}
		c.JSON(http.StatusServiceUnavailable, gin.H{"error": speech.Unavailable("audio asset is unavailable")})
		return
	}
	defer reader.Close()
	c.Header("Content-Type", meta.ContentType)
	c.Header("Content-Disposition", `inline; filename="`+meta.FileName+`"`)
	c.Header("Cache-Control", "private, max-age=3600")
	c.Header("X-Content-Type-Options", "nosniff")
	c.Status(http.StatusOK)
	limit := int64(asset.MaxAudioBytes)
	if meta.Kind == asset.KindVoiceModelArtifact {
		limit = asset.MaxVoiceModelBytes
	}
	_, _ = io.Copy(c.Writer, io.LimitReader(reader, limit))
}

func (g *Gateway) deleteAsset(c *gin.Context) {
	if g.assets == nil {
		c.JSON(http.StatusServiceUnavailable, gin.H{"error": speech.Unavailable("asset storage is not configured")})
		return
	}
	p, _ := tenant.From(c.Request.Context())
	meta, err := g.assets.Get(c.Request.Context(), p.TenantID, c.Param("id"))
	if err != nil {
		if errors.Is(err, asset.ErrNotFound) {
			c.JSON(http.StatusNotFound, gin.H{"error": speech.APIError(
				speech.CodeAssetNotFound, "asset not found", false, http.StatusNotFound)})
			return
		}
		c.JSON(http.StatusServiceUnavailable, gin.H{"error": speech.Unavailable("audio asset is unavailable")})
		return
	}
	if meta.TenantID != p.TenantID {
		c.JSON(http.StatusNotFound, gin.H{"error": speech.APIError(
			speech.CodeAssetNotFound, "asset not found", false, http.StatusNotFound)})
		return
	}
	objectErr := g.objects.Delete(c.Request.Context(), meta.ObjectKey)
	metaErr := g.assets.Delete(c.Request.Context(), p.TenantID, meta.ID)
	if metaErr != nil && !errors.Is(metaErr, asset.ErrNotFound) {
		c.JSON(http.StatusServiceUnavailable, gin.H{"error": speech.Unavailable("audio asset could not be deleted")})
		return
	}
	if objectErr != nil && !os.IsNotExist(objectErr) {
		c.JSON(http.StatusServiceUnavailable, gin.H{"error": speech.Unavailable("audio object could not be deleted")})
		return
	}
	c.Status(http.StatusNoContent)
}
