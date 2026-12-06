package gateway

import (
	"net/http"
	"strconv"
	"strings"

	"github.com/gin-gonic/gin"
	"github.com/nexusflow/nexusflow/backend/internal/asset"
	"github.com/nexusflow/nexusflow/backend/internal/speech"
	"github.com/nexusflow/nexusflow/backend/internal/tenant"
)

func (g *Gateway) speechVoiceUnavailable(c *gin.Context) bool {
	if g.speech != nil {
		return false
	}
	c.JSON(http.StatusServiceUnavailable, gin.H{"error": speech.Unavailable(
		"shared voice service is not configured",
	)})
	return true
}

func (g *Gateway) uploadVoiceArtifact(c *gin.Context) {
	if g.assets == nil || g.objects == nil {
		c.JSON(http.StatusServiceUnavailable, gin.H{"error": speech.Unavailable(
			"voice artifact storage is not configured",
		)})
		return
	}
	if !strings.HasPrefix(c.GetHeader("Content-Type"), "multipart/form-data") {
		c.JSON(http.StatusBadRequest, gin.H{"error": speech.Invalid(
			"multipart/form-data with file is required",
		)})
		return
	}
	c.Request.Body = http.MaxBytesReader(
		c.Writer, c.Request.Body, asset.MaxVoiceModelBytes+(1<<20),
	)
	header, err := c.FormFile("file")
	if err != nil {
		c.JSON(http.StatusBadRequest, gin.H{"error": speech.Invalid("file is required")})
		return
	}
	if header.Size <= 0 || header.Size > asset.MaxVoiceModelBytes {
		c.JSON(http.StatusBadRequest, gin.H{"error": speech.Invalid(
			"voice artifact must be between 1 byte and 2 GiB",
		)})
		return
	}
	file, err := header.Open()
	if err != nil {
		c.JSON(http.StatusBadRequest, gin.H{"error": speech.Invalid(
			"voice artifact could not be read",
		)})
		return
	}
	defer file.Close()
	p, _ := tenant.From(c.Request.Context())
	contentType := strings.TrimSpace(header.Header.Get("Content-Type"))
	saved, err := asset.CreateArtifact(
		c.Request.Context(), g.assets, g.objects, asset.Asset{
			TenantID: p.TenantID, OwnerID: p.UserID,
			Kind: asset.KindVoiceModelArtifact, FileName: header.Filename,
			ContentType: contentType,
		}, file, header.Size,
	)
	if err != nil {
		g.logger.Warn("store voice artifact failed", "error", err)
		c.JSON(http.StatusServiceUnavailable, gin.H{"error": speech.Unavailable(
			"voice artifact could not be stored",
		)})
		return
	}
	c.JSON(http.StatusCreated, gin.H{"artifact": saved})
}

func (g *Gateway) createVoiceProfile(c *gin.Context) {
	if g.speechVoiceUnavailable(c) {
		return
	}
	var request speech.CreateVoiceProfileRequest
	if err := c.ShouldBindJSON(&request); err != nil {
		c.JSON(http.StatusBadRequest, gin.H{"error": speech.Invalid("invalid JSON request")})
		return
	}
	profile, err := g.speech.CreateVoiceProfile(c.Request.Context(), gatewaySpeechMeta(c), request)
	if err != nil {
		writeGatewaySpeechError(c, err)
		return
	}
	c.JSON(http.StatusCreated, gin.H{"profile": profile})
}

func (g *Gateway) listVoiceProfiles(c *gin.Context) {
	if g.speechVoiceUnavailable(c) {
		return
	}
	profiles, err := g.speech.ListVoiceProfiles(c.Request.Context(), gatewaySpeechMeta(c))
	if err != nil {
		writeGatewaySpeechError(c, err)
		return
	}
	c.JSON(http.StatusOK, gin.H{"profiles": profiles})
}

func (g *Gateway) voiceCapabilities(c *gin.Context) {
	if g.speechVoiceUnavailable(c) {
		return
	}
	caps, err := g.speech.VoiceCapabilities(c.Request.Context(), gatewaySpeechMeta(c))
	if err != nil {
		writeGatewaySpeechError(c, err)
		return
	}
	c.JSON(http.StatusOK, caps)
}

func (g *Gateway) listAuthorizedVoices(c *gin.Context) {
	if g.speechVoiceUnavailable(c) {
		return
	}
	voices, err := g.speech.ListAuthorizedVoices(
		c.Request.Context(), gatewaySpeechMeta(c),
		strings.TrimSpace(c.Query("product_id")),
		strings.TrimSpace(c.Query("account_id")),
		strings.TrimSpace(c.Query("persona_id")),
		strings.TrimSpace(c.Query("project_id")),
	)
	if err != nil {
		writeGatewaySpeechError(c, err)
		return
	}
	c.JSON(http.StatusOK, gin.H{"voices": voices})
}

func (g *Gateway) getVoiceProfile(c *gin.Context) {
	if g.speechVoiceUnavailable(c) {
		return
	}
	profile, grants, versions, err := g.speech.GetVoiceProfile(
		c.Request.Context(), gatewaySpeechMeta(c), c.Param("id"),
	)
	if err != nil {
		writeGatewaySpeechError(c, err)
		return
	}
	c.JSON(http.StatusOK, gin.H{
		"profile": profile, "grants": grants, "versions": versions,
	})
}

func (g *Gateway) updateVoiceAuthorization(c *gin.Context) {
	if g.speechVoiceUnavailable(c) {
		return
	}
	var authorization speech.VoiceAuthorization
	if err := c.ShouldBindJSON(&authorization); err != nil {
		c.JSON(http.StatusBadRequest, gin.H{"error": speech.Invalid("invalid JSON request")})
		return
	}
	profile, err := g.speech.UpdateVoiceAuthorization(
		c.Request.Context(), gatewaySpeechMeta(c), c.Param("id"), authorization,
	)
	if err != nil {
		writeGatewaySpeechError(c, err)
		return
	}
	c.JSON(http.StatusOK, gin.H{"profile": profile})
}

func (g *Gateway) createVoiceGrant(c *gin.Context) {
	if g.speechVoiceUnavailable(c) {
		return
	}
	var request speech.CreateVoiceGrantRequest
	if err := c.ShouldBindJSON(&request); err != nil {
		c.JSON(http.StatusBadRequest, gin.H{"error": speech.Invalid("invalid JSON request")})
		return
	}
	grant, err := g.speech.CreateVoiceGrant(
		c.Request.Context(), gatewaySpeechMeta(c), c.Param("id"), request,
	)
	if err != nil {
		writeGatewaySpeechError(c, err)
		return
	}
	c.JSON(http.StatusCreated, gin.H{"grant": grant})
}

func (g *Gateway) revokeVoiceGrant(c *gin.Context) {
	if g.speechVoiceUnavailable(c) {
		return
	}
	if err := g.speech.RevokeVoiceGrant(
		c.Request.Context(), gatewaySpeechMeta(c), c.Param("id"), c.Param("grantId"),
	); err != nil {
		writeGatewaySpeechError(c, err)
		return
	}
	c.Status(http.StatusNoContent)
}

func (g *Gateway) createVoiceModelVersion(c *gin.Context) {
	if g.speechVoiceUnavailable(c) {
		return
	}
	var request speech.CreateVoiceModelRequest
	if err := c.ShouldBindJSON(&request); err != nil {
		c.JSON(http.StatusBadRequest, gin.H{"error": speech.Invalid("invalid JSON request")})
		return
	}
	version, err := g.speech.CreateVoiceModelVersion(
		c.Request.Context(), gatewaySpeechMeta(c), c.Param("id"), request,
	)
	if err != nil {
		writeGatewaySpeechError(c, err)
		return
	}
	c.JSON(http.StatusCreated, gin.H{"version": version})
}

func (g *Gateway) listVoiceModelVersions(c *gin.Context) {
	if g.speechVoiceUnavailable(c) {
		return
	}
	versions, err := g.speech.ListVoiceModelVersions(
		c.Request.Context(), gatewaySpeechMeta(c), c.Param("id"),
	)
	if err != nil {
		writeGatewaySpeechError(c, err)
		return
	}
	c.JSON(http.StatusOK, gin.H{"versions": versions})
}

func (g *Gateway) publishVoiceModelVersion(c *gin.Context) {
	if g.speechVoiceUnavailable(c) {
		return
	}
	version, err := g.speech.PublishVoiceModelVersion(
		c.Request.Context(), gatewaySpeechMeta(c), c.Param("id"), c.Param("versionId"),
	)
	if err != nil {
		writeGatewaySpeechError(c, err)
		return
	}
	c.JSON(http.StatusOK, gin.H{"version": version})
}

func (g *Gateway) rollbackVoiceModelVersion(c *gin.Context) {
	if g.speechVoiceUnavailable(c) {
		return
	}
	var request speech.RollbackVoiceRequest
	if err := c.ShouldBindJSON(&request); err != nil {
		c.JSON(http.StatusBadRequest, gin.H{"error": speech.Invalid("invalid JSON request")})
		return
	}
	version, err := g.speech.RollbackVoiceModelVersion(
		c.Request.Context(), gatewaySpeechMeta(c), c.Param("id"), c.Param("versionId"), request,
	)
	if err != nil {
		writeGatewaySpeechError(c, err)
		return
	}
	c.JSON(http.StatusOK, gin.H{"version": version})
}

func (g *Gateway) archiveVoiceProfile(c *gin.Context) {
	if g.speechVoiceUnavailable(c) {
		return
	}
	var request speech.ArchiveVoiceRequest
	if err := c.ShouldBindJSON(&request); err != nil {
		c.JSON(http.StatusBadRequest, gin.H{"error": speech.Invalid("invalid JSON request")})
		return
	}
	profile, archive, err := g.speech.ArchiveVoiceProfile(
		c.Request.Context(), gatewaySpeechMeta(c), c.Param("id"), request,
	)
	if err != nil {
		writeGatewaySpeechError(c, err)
		return
	}
	c.JSON(http.StatusOK, gin.H{"profile": profile, "archive": archive})
}

func (g *Gateway) restoreVoiceProfile(c *gin.Context) {
	if g.speechVoiceUnavailable(c) {
		return
	}
	profile, err := g.speech.RestoreVoiceProfile(
		c.Request.Context(), gatewaySpeechMeta(c), c.Param("id"),
	)
	if err != nil {
		writeGatewaySpeechError(c, err)
		return
	}
	c.JSON(http.StatusOK, gin.H{"profile": profile, "restored": true})
}

func (g *Gateway) createVoiceTrainingJob(c *gin.Context) {
	if g.speechVoiceUnavailable(c) {
		return
	}
	var request speech.CreateVoiceTrainingJobRequest
	if err := c.ShouldBindJSON(&request); err != nil {
		c.JSON(http.StatusBadRequest, gin.H{"error": speech.Invalid("invalid JSON request")})
		return
	}
	job, err := g.speech.CreateVoiceTrainingJob(
		c.Request.Context(), gatewaySpeechMeta(c), c.Param("id"), request,
	)
	if err != nil {
		writeGatewaySpeechError(c, err)
		return
	}
	c.JSON(http.StatusCreated, gin.H{"training_job": job})
}

func (g *Gateway) updateVoiceTrainingJob(c *gin.Context) {
	if g.speechVoiceUnavailable(c) {
		return
	}
	var request speech.UpdateVoiceTrainingJobRequest
	if err := c.ShouldBindJSON(&request); err != nil {
		c.JSON(http.StatusBadRequest, gin.H{"error": speech.Invalid("invalid JSON request")})
		return
	}
	job, err := g.speech.UpdateVoiceTrainingJob(
		c.Request.Context(), gatewaySpeechMeta(c), c.Param("id"), request,
	)
	if err != nil {
		writeGatewaySpeechError(c, err)
		return
	}
	c.JSON(http.StatusOK, gin.H{"training_job": job})
}

func (g *Gateway) getVoiceTrainingJob(c *gin.Context) {
	if g.speechVoiceUnavailable(c) {
		return
	}
	job, err := g.speech.GetVoiceTrainingJob(
		c.Request.Context(), gatewaySpeechMeta(c), c.Param("id"),
	)
	if err != nil {
		writeGatewaySpeechError(c, err)
		return
	}
	c.JSON(http.StatusOK, gin.H{"training_job": job})
}

func (g *Gateway) listVoiceTrainingJobs(c *gin.Context) {
	if g.speechVoiceUnavailable(c) {
		return
	}
	jobs, err := g.speech.ListVoiceTrainingJobs(
		c.Request.Context(), gatewaySpeechMeta(c), strings.TrimSpace(c.Query("profile_id")),
	)
	if err != nil {
		writeGatewaySpeechError(c, err)
		return
	}
	c.JSON(http.StatusOK, gin.H{"training_jobs": jobs})
}

func (g *Gateway) getVoiceTrainingLog(c *gin.Context) {
	if g.speechVoiceUnavailable(c) {
		return
	}
	log, err := g.speech.GetVoiceTrainingLog(
		c.Request.Context(), gatewaySpeechMeta(c), c.Param("id"),
	)
	if err != nil {
		writeGatewaySpeechError(c, err)
		return
	}
	c.JSON(http.StatusOK, gin.H{"training_log": log})
}

func (g *Gateway) cancelVoiceTrainingJob(c *gin.Context) {
	if g.speechVoiceUnavailable(c) {
		return
	}
	job, err := g.speech.CancelVoiceTrainingJob(
		c.Request.Context(), gatewaySpeechMeta(c), c.Param("id"),
	)
	if err != nil {
		writeGatewaySpeechError(c, err)
		return
	}
	c.JSON(http.StatusAccepted, gin.H{"training_job": job, "cancellation_requested": true})
}

func (g *Gateway) listVoiceArtifacts(c *gin.Context) {
	if g.speechVoiceUnavailable(c) {
		return
	}
	artifacts, err := g.speech.ListVoiceArtifacts(
		c.Request.Context(), gatewaySpeechMeta(c), strings.TrimSpace(c.Query("profile_id")),
	)
	if err != nil {
		writeGatewaySpeechError(c, err)
		return
	}
	c.JSON(http.StatusOK, gin.H{"artifacts": artifacts})
}

func (g *Gateway) listVoiceAudit(c *gin.Context) {
	if g.speechVoiceUnavailable(c) {
		return
	}
	limit := 100
	if raw := strings.TrimSpace(c.Query("limit")); raw != "" {
		if parsed, err := strconv.Atoi(raw); err == nil {
			limit = parsed
		}
	}
	events, err := g.speech.ListVoiceAudit(
		c.Request.Context(), gatewaySpeechMeta(c), strings.TrimSpace(c.Query("profile_id")), limit,
	)
	if err != nil {
		writeGatewaySpeechError(c, err)
		return
	}
	c.JSON(http.StatusOK, gin.H{"events": events})
}
