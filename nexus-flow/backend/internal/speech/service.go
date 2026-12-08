package speech

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"log/slog"
	"math"
	"net/http"
	"strings"
	"time"

	"github.com/google/uuid"
	"github.com/nexusflow/nexusflow/backend/internal/asset"
	"github.com/nexusflow/nexusflow/backend/internal/capability"
	"github.com/nexusflow/nexusflow/backend/internal/platform/metrics"
	"github.com/nexusflow/nexusflow/backend/internal/store"
)

type ServiceConfig struct {
	ServiceToken   string
	RequestTimeout time.Duration
	MaxConcurrency int
	MaxPending     int
	Quota          RequestQuota
	Voices         VoiceStore
	Trainer        VoiceTrainer
}

type Service struct {
	assets         asset.Store
	objects        store.ObjectStore
	provider       Provider
	capabilities   capability.Store
	governor       *Governor
	quota          RequestQuota
	voices         VoiceStore
	trainer        VoiceTrainer
	token          string
	requestTimeout time.Duration
	logger         *slog.Logger
}

func NewService(
	assets asset.Store,
	objects store.ObjectStore,
	provider Provider,
	capabilities capability.Store,
	logger *slog.Logger,
	cfg ServiceConfig,
) *Service {
	if cfg.RequestTimeout <= 0 {
		cfg.RequestTimeout = 3 * time.Minute
	}
	if cfg.Quota == nil {
		cfg.Quota = UnlimitedQuota{}
	}
	if cfg.Voices == nil {
		cfg.Voices = NewMemoryVoiceStore()
	}
	return &Service{
		assets: assets, objects: objects, provider: provider,
		capabilities:   capabilities,
		governor:       NewGovernor(cfg.MaxConcurrency, cfg.MaxPending),
		quota:          cfg.Quota,
		voices:         cfg.Voices,
		trainer:        cfg.Trainer,
		token:          strings.TrimSpace(cfg.ServiceToken),
		requestTimeout: cfg.RequestTimeout, logger: logger,
	}
}

func (s *Service) Handler() http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("GET /healthz", s.health)
	mux.Handle("GET /metrics", metrics.Handler())
	mux.HandleFunc("POST /v1/asr", s.asr)
	mux.HandleFunc("POST /v1/tts", s.tts)
	mux.HandleFunc("POST /v1/voices/profiles", s.createVoiceProfile)
	mux.HandleFunc("GET /v1/voices/profiles", s.listVoiceProfiles)
	mux.HandleFunc("GET /v1/voices/profiles/{id}", s.getVoiceProfile)
	mux.HandleFunc("GET /v1/voices/capabilities", s.voiceCapabilities)
	mux.HandleFunc("GET /v1/voices/artifacts", s.listVoiceArtifacts)
	mux.HandleFunc("GET /v1/voices/available", s.listAuthorizedVoices)
	mux.HandleFunc("PUT /v1/voices/profiles/{id}/authorization", s.updateVoiceAuthorization)
	mux.HandleFunc("POST /v1/voices/profiles/{id}/grants", s.createVoiceGrant)
	mux.HandleFunc("DELETE /v1/voices/profiles/{id}/grants/{grantID}", s.revokeVoiceGrant)
	mux.HandleFunc("POST /v1/voices/profiles/{id}/versions", s.createVoiceModelVersion)
	mux.HandleFunc("GET /v1/voices/profiles/{id}/versions", s.listVoiceModelVersions)
	mux.HandleFunc(
		"POST /v1/voices/profiles/{id}/versions/{versionID}/publish",
		s.publishVoiceModelVersion,
	)
	mux.HandleFunc(
		"POST /v1/voices/profiles/{id}/versions/{versionID}/rollback",
		s.rollbackVoiceModelVersion,
	)
	mux.HandleFunc("POST /v1/voices/profiles/{id}/archive", s.archiveVoiceProfile)
	mux.HandleFunc("POST /v1/voices/profiles/{id}/restore", s.restoreVoiceProfile)
	mux.HandleFunc("POST /v1/voices/profiles/{id}/training-jobs", s.createVoiceTrainingJob)
	mux.HandleFunc("GET /v1/voices/training-jobs", s.listVoiceTrainingJobs)
	mux.HandleFunc("GET /v1/voices/training-jobs/{id}", s.getVoiceTrainingJob)
	mux.HandleFunc("GET /v1/voices/training-jobs/{id}/log", s.getVoiceTrainingLog)
	mux.HandleFunc("POST /v1/voices/training-jobs/{id}/cancel", s.cancelVoiceTrainingJob)
	mux.HandleFunc("PATCH /v1/voices/training-jobs/{id}", s.updateVoiceTrainingJob)
	mux.HandleFunc("GET /v1/voices/audit", s.listVoiceAudit)
	return mux
}

func (s *Service) health(w http.ResponseWriter, r *http.Request) {
	asrReady := providerASRReady(s.provider)
	ttsReady := providerTTSReady(s.provider)
	ready := asrReady && ttsReady
	status := "ok"
	if !ready {
		status = "degraded"
	}
	payload := map[string]any{
		"status":          status,
		"provider":        providerName(s.provider),
		"ready":           ready,
		"asr_ready":       asrReady,
		"tts_ready":       ttsReady,
		"asr_model":       providerASRModel(s.provider),
		"tts_model":       providerTTSModel(s.provider),
		"voice_catalog":   "ready",
		"max_concurrency": s.governor.maxActive,
		"max_pending":     s.governor.maxPending,
	}
	if routed, ok := s.provider.(*RoutedProvider); ok && routed.Voice != nil {
		payload["voice_engines"] = routed.Voice.Health(r.Context())
	}
	writeJSON(w, http.StatusOK, payload)
}

func (s *Service) asr(w http.ResponseWriter, r *http.Request) {
	meta, ok := s.authorize(w, r)
	if !ok {
		return
	}
	started := time.Now()
	if !providerASRReady(s.provider) {
		s.recordResult(meta, CapabilityASR, providerASRModel(s.provider), started,
			http.StatusServiceUnavailable, CodeCapabilityUnavailable,
			BillingUnitAudioMillisecond, 0)
		writeSpeechError(w, Unavailable("ASR provider is not configured"), meta.TraceID)
		return
	}
	var req ASRRequest
	if err := decodeJSON(w, r, &req); err != nil {
		s.record(meta, capability.Call{
			Capability: CapabilityASR, Route: "offline", Status: "error",
			HTTPStatus: http.StatusBadRequest, ErrorCode: CodeInvalidRequest,
			LatencyMS: time.Since(started).Milliseconds(), TraceID: meta.TraceID,
		})
		writeSpeechError(w, Invalid(err.Error()), meta.TraceID)
		return
	}
	req.AssetID = strings.TrimSpace(req.AssetID)
	if req.AssetID == "" {
		s.recordResult(meta, CapabilityASR, "", started, http.StatusBadRequest,
			CodeInvalidRequest, BillingUnitAudioMillisecond, 0)
		writeSpeechError(w, Invalid("asset_id is required"), meta.TraceID)
		return
	}
	priority, err := NormalizePriority(req.Priority)
	if err != nil {
		s.recordResult(meta, CapabilityASR, "", started, http.StatusBadRequest,
			CodeInvalidRequest, BillingUnitAudioMillisecond, 0)
		writeSpeechError(w, Invalid(err.Error()), meta.TraceID)
		return
	}
	if !s.reserveQuota(w, r, meta, CapabilityASR, started) {
		return
	}

	ctx, cancel := context.WithTimeout(r.Context(), s.requestTimeout)
	defer cancel()
	queueWait, release, err := s.governor.Acquire(ctx, priority)
	if err != nil {
		metrics.SpeechQueueWait.WithLabelValues(CapabilityASR).Observe(queueWait.Seconds())
		if errors.Is(err, ErrQueueFull) {
			s.record(meta, capability.Call{
				Capability: CapabilityASR, Route: "offline", Status: "error",
				HTTPStatus: http.StatusTooManyRequests, ErrorCode: CodeCapacityExceeded,
				LatencyMS: time.Since(started).Milliseconds(), TraceID: meta.TraceID,
			})
			writeSpeechError(w, APIError(CodeCapacityExceeded,
				"speech worker queue is full; retry later", true, http.StatusTooManyRequests), meta.TraceID)
			return
		}
		s.record(meta, capability.Call{
			Capability: CapabilityASR, Route: "offline", Status: "error",
			HTTPStatus: http.StatusServiceUnavailable, ErrorCode: CodeCapabilityUnavailable,
			LatencyMS: time.Since(started).Milliseconds(), TraceID: meta.TraceID,
		})
		writeSpeechError(w, Unavailable("speech request timed out waiting for capacity"), meta.TraceID)
		return
	}
	defer s.releaseSpeech(release)
	metrics.SpeechQueueWait.WithLabelValues(CapabilityASR).Observe(queueWait.Seconds())
	s.observeQueue()

	input, reader, err := asset.Open(ctx, s.assets, s.objects, meta.TenantID, req.AssetID)
	if err != nil {
		if errors.Is(err, asset.ErrNotFound) {
			s.recordResult(meta, CapabilityASR, "", started, http.StatusNotFound,
				CodeAssetNotFound, BillingUnitAudioMillisecond, 0)
			writeSpeechError(w, APIError(CodeAssetNotFound, "audio asset not found",
				false, http.StatusNotFound), meta.TraceID)
		} else {
			s.recordResult(meta, CapabilityASR, "", started, http.StatusServiceUnavailable,
				CodeCapabilityUnavailable, BillingUnitAudioMillisecond, 0)
			writeSpeechError(w, Unavailable("audio asset is unavailable"), meta.TraceID)
		}
		return
	}
	data, err := io.ReadAll(io.LimitReader(reader, asset.MaxAudioBytes+1))
	_ = reader.Close()
	if err != nil || len(data) == 0 || len(data) > asset.MaxAudioBytes {
		s.recordResult(meta, CapabilityASR, "", started, http.StatusServiceUnavailable,
			CodeCapabilityUnavailable, BillingUnitAudioMillisecond, 0)
		writeSpeechError(w, Unavailable("audio asset could not be read"), meta.TraceID)
		return
	}

	transcript, err := s.provider.Transcribe(ctx, TranscribeInput{
		Data: data, FileName: input.FileName, ContentType: input.ContentType,
		Language: strings.TrimSpace(req.Language), Prompt: strings.TrimSpace(req.Prompt),
		Meta: meta,
	})
	if err != nil {
		httpStatus, code := speechErrorStatus(err)
		s.record(meta, capability.Call{
			Capability: CapabilityASR, Route: "offline", Model: s.provider.ASRModel(),
			Status: "error", HTTPStatus: httpStatus, ErrorCode: code,
			LatencyMS: time.Since(started).Milliseconds(), TraceID: meta.TraceID,
			BillingUnit: BillingUnitAudioMillisecond,
		})
		writeSpeechError(w, err, meta.TraceID)
		return
	}
	seconds := transcript.AudioSeconds
	if seconds <= 0 {
		s.recordResult(meta, CapabilityASR, s.provider.ASRModel(), started,
			http.StatusServiceUnavailable, CodeCapabilityUnavailable,
			BillingUnitAudioMillisecond, 0)
		writeSpeechError(w, Unavailable("speech provider did not return a billable audio duration"),
			meta.TraceID)
		return
	}
	units := int64(math.Ceil(seconds * 1000))
	s.record(meta, capability.Call{
		Capability: CapabilityASR, Route: "offline", Model: s.provider.ASRModel(),
		Status: "success", HTTPStatus: http.StatusOK,
		LatencyMS: time.Since(started).Milliseconds(), TraceID: meta.TraceID,
		BillableUnits: units, BillingUnit: BillingUnitAudioMillisecond,
	})
	writeJSON(w, http.StatusOK, ASRResponse{
		Text: transcript.Text, Language: transcript.Language, AssetID: input.ID,
		Model: s.provider.ASRModel(), Provider: s.provider.Name(),
		Device: transcript.Device, DurationMS: time.Since(started).Milliseconds(),
		ProviderMS: transcript.ProcessingMS, AudioSeconds: seconds,
		BillableUnits: units, BillingUnit: BillingUnitAudioMillisecond, TraceID: meta.TraceID,
	})
}

func (s *Service) tts(w http.ResponseWriter, r *http.Request) {
	meta, ok := s.authorize(w, r)
	if !ok {
		return
	}
	started := time.Now()
	if !providerTTSReady(s.provider) {
		s.recordResult(meta, CapabilityTTS, providerTTSModel(s.provider), started,
			http.StatusServiceUnavailable, CodeCapabilityUnavailable, BillingUnitCharacter, 0)
		writeSpeechError(w, Unavailable("TTS provider is not configured"), meta.TraceID)
		return
	}
	var req TTSRequest
	if err := decodeJSON(w, r, &req); err != nil {
		s.recordResult(meta, CapabilityTTS, "", started, http.StatusBadRequest,
			CodeInvalidRequest, BillingUnitCharacter, 0)
		writeSpeechError(w, Invalid(err.Error()), meta.TraceID)
		return
	}
	req.Text = strings.TrimSpace(req.Text)
	if req.Text == "" {
		s.recordResult(meta, CapabilityTTS, "", started, http.StatusBadRequest,
			CodeInvalidRequest, BillingUnitCharacter, 0)
		writeSpeechError(w, Invalid("text is required"), meta.TraceID)
		return
	}
	if len([]rune(req.Text)) > 10000 {
		s.recordResult(meta, CapabilityTTS, "", started, http.StatusBadRequest,
			CodeInvalidRequest, BillingUnitCharacter, 0)
		writeSpeechError(w, Invalid("text exceeds the 10000-character offline limit"), meta.TraceID)
		return
	}
	priority, err := NormalizePriority(req.Priority)
	if err != nil {
		s.recordResult(meta, CapabilityTTS, "", started, http.StatusBadRequest,
			CodeInvalidRequest, BillingUnitCharacter, 0)
		writeSpeechError(w, Invalid(err.Error()), meta.TraceID)
		return
	}
	format := strings.ToLower(strings.TrimSpace(req.Format))
	if format == "" {
		format = "mp3"
	}
	contentType := asset.ContentTypeForFormat(format)
	if contentType == "" {
		s.recordResult(meta, CapabilityTTS, "", started, http.StatusBadRequest,
			CodeInvalidRequest, BillingUnitCharacter, 0)
		writeSpeechError(w, Invalid("format must be wav, mp3, m4a, ogg, flac or webm"), meta.TraceID)
		return
	}
	if req.Speed < 0 || req.Speed > 4 {
		s.recordResult(meta, CapabilityTTS, "", started, http.StatusBadRequest,
			CodeInvalidRequest, BillingUnitCharacter, 0)
		writeSpeechError(w, Invalid("speed must be between 0 and 4"), meta.TraceID)
		return
	}
	voice := strings.TrimSpace(req.Voice)
	if voice == "" {
		voice = "alloy"
	}
	selection, err := s.resolveVoice(r.Context(), meta, req)
	if err != nil {
		s.auditVoiceDenied(r.Context(), meta, req, err)
		s.recordResult(meta, CapabilityTTS, "", started, speechErrorStatusOrBadRequest(err),
			speechErrorCodeOrInvalid(err), BillingUnitCharacter, 0)
		writeSpeechError(w, err, meta.TraceID)
		return
	}
	if selection.Profile.ID != "" {
		voice = strings.TrimSpace(selection.Profile.Name)
		if voice == "" {
			voice = selection.Profile.ID
		}
	}
	if !s.reserveQuota(w, r, meta, CapabilityTTS, started) {
		return
	}

	ctx, cancel := context.WithTimeout(r.Context(), s.requestTimeout)
	defer cancel()
	queueWait, release, err := s.governor.Acquire(ctx, priority)
	if err != nil {
		metrics.SpeechQueueWait.WithLabelValues(CapabilityTTS).Observe(queueWait.Seconds())
		if errors.Is(err, ErrQueueFull) {
			s.recordResult(meta, CapabilityTTS, "", started, http.StatusTooManyRequests,
				CodeCapacityExceeded, BillingUnitCharacter, 0)
			writeSpeechError(w, APIError(CodeCapacityExceeded,
				"speech worker queue is full; retry later", true, http.StatusTooManyRequests), meta.TraceID)
			return
		}
		s.recordResult(meta, CapabilityTTS, "", started, http.StatusServiceUnavailable,
			CodeCapabilityUnavailable, BillingUnitCharacter, 0)
		writeSpeechError(w, Unavailable("speech request timed out waiting for capacity"), meta.TraceID)
		return
	}
	defer s.releaseSpeech(release)
	metrics.SpeechQueueWait.WithLabelValues(CapabilityTTS).Observe(queueWait.Seconds())
	s.observeQueue()

	synth, err := s.provider.Synthesize(ctx, SynthesisInput{
		Text: req.Text, Voice: voice, Format: format, Speed: req.Speed, Meta: meta,
		VoiceProfileID:      selection.Profile.ID,
		VoiceModelVersionID: selection.Version.ID,
		VoiceModelVersion:   selection.Version.Version,
		VoiceEngine:         selection.Version.Engine,
		ReferenceAssetID:    selection.Profile.ReferenceAssetID,
		ArtifactAssetID:     selection.Version.ArtifactAssetID,
		ProductID:           req.ProductID,
		Operation:           ttsOperation(req),
		Scope: VoiceScope{
			AccountID: req.AccountID, PersonaID: req.PersonaID, ProjectID: req.ProjectID,
		},
	})
	if err != nil {
		httpStatus, code := speechErrorStatus(err)
		s.record(meta, capability.Call{
			Capability: CapabilityTTS, Route: "offline", Model: s.provider.TTSModel(),
			Status: "error", HTTPStatus: httpStatus, ErrorCode: code,
			LatencyMS: time.Since(started).Milliseconds(), TraceID: meta.TraceID,
			BillingUnit: BillingUnitCharacter,
		})
		writeSpeechError(w, err, meta.TraceID)
		return
	}
	outputFormat := asset.FormatForContentType(synth.ContentType)
	if outputFormat == "" {
		s.recordResult(meta, CapabilityTTS, s.provider.TTSModel(), started,
			http.StatusServiceUnavailable, CodeCapabilityUnavailable,
			BillingUnitCharacter, 0)
		writeSpeechError(w, Unavailable("speech provider returned an unsupported audio format"),
			meta.TraceID)
		return
	}
	output, err := asset.CreateAudio(ctx, s.assets, s.objects, asset.Asset{
		TenantID: meta.TenantID, OwnerID: meta.UserID, Kind: asset.KindAudioOutput,
		FileName: "speech-" + uuid.NewString() + "." + outputFormat, ContentType: synth.ContentType,
	}, synth.Data)
	if err != nil {
		s.record(meta, capability.Call{
			Capability: CapabilityTTS, Route: "offline", Model: s.provider.TTSModel(),
			Status: "error", HTTPStatus: http.StatusServiceUnavailable,
			ErrorCode: CodeCapabilityUnavailable,
			LatencyMS: time.Since(started).Milliseconds(), TraceID: meta.TraceID,
			BillingUnit: BillingUnitCharacter,
		})
		writeSpeechError(w, Unavailable("synthesized audio could not be stored"), meta.TraceID)
		return
	}
	units := int64(len([]rune(req.Text)))
	if selection.Profile.ID != "" {
		s.auditVoice(r.Context(), meta, VoiceAuditEvent{
			ProfileID:      selection.Profile.ID,
			ModelVersionID: selection.Version.ID,
			ProductID:      req.ProductID,
			Action:         "voice.tts." + ttsOperation(req),
			Decision:       "allow",
			Metadata: map[string]any{
				"output_asset_id":    output.ID,
				"engine":             selection.Version.Engine,
				"version":            selection.Version.Version,
				"reference_asset_id": selection.Profile.ReferenceAssetID,
				"artifact_asset_id":  selection.Version.ArtifactAssetID,
				"training_job_id":    selection.Version.TrainingJobID,
				"product_id":         req.ProductID,
				"account_id":         req.AccountID,
				"persona_id":         req.PersonaID,
				"project_id":         req.ProjectID,
			},
		})
	}
	s.record(meta, capability.Call{
		Capability: CapabilityTTS, Route: "offline", Model: s.provider.TTSModel(),
		Status: "success", HTTPStatus: http.StatusOK,
		LatencyMS: time.Since(started).Milliseconds(), TraceID: meta.TraceID,
		BillableUnits: units, BillingUnit: BillingUnitCharacter,
	})
	writeJSON(w, http.StatusOK, TTSResponse{
		AssetID: output.ID, ContentType: output.ContentType, SizeBytes: output.SizeBytes,
		Model: s.provider.TTSModel(), Voice: voice,
		VoiceProfileID:      selection.Profile.ID,
		VoiceModelVersionID: selection.Version.ID,
		VoiceModelVersion:   selection.Version.Version,
		Provider:            s.provider.Name(),
		Device:              synth.Device,
		LatencyMS:           time.Since(started).Milliseconds(), BillableUnits: units,
		BillingUnit: BillingUnitCharacter, TraceID: meta.TraceID,
	})
}

func speechErrorStatusOrBadRequest(err error) int {
	status, _ := speechErrorStatus(err)
	if status == http.StatusServiceUnavailable {
		return http.StatusBadRequest
	}
	return status
}

func speechErrorCodeOrInvalid(err error) string {
	var speechErr *Error
	if errors.As(err, &speechErr) {
		return speechErr.Code
	}
	return CodeInvalidRequest
}

func (s *Service) authorize(w http.ResponseWriter, r *http.Request) (Meta, bool) {
	if s.token == "" {
		writeSpeechError(w, APIError("SERVICE_AUTH_NOT_CONFIGURED",
			"speech service token is not configured", false, http.StatusServiceUnavailable),
			r.Header.Get("x-trace-id"))
		return Meta{}, false
	}
	if strings.TrimSpace(r.Header.Get("Authorization")) != "Bearer "+s.token {
		writeSpeechError(w, APIError("UNAUTHORIZED", "invalid service credential",
			false, http.StatusUnauthorized), r.Header.Get("x-trace-id"))
		return Meta{}, false
	}
	tenantID := strings.TrimSpace(r.Header.Get("x-tenant-id"))
	if tenantID == "" {
		writeSpeechError(w, Invalid("x-tenant-id is required"), r.Header.Get("x-trace-id"))
		return Meta{}, false
	}
	traceID := strings.TrimSpace(r.Header.Get("x-trace-id"))
	if traceID == "" {
		traceID = uuid.NewString()
	}
	requestID := strings.TrimSpace(r.Header.Get("x-request-id"))
	if requestID == "" {
		requestID = uuid.NewString()
	}
	return Meta{
		TenantID: tenantID, UserID: strings.TrimSpace(r.Header.Get("x-user-id")),
		TraceID: traceID, RequestID: requestID,
	}, true
}

func (s *Service) record(meta Meta, call capability.Call) {
	status := call.Status
	if status == "" && call.HTTPStatus >= 400 {
		status = "error"
	}
	if status == "" {
		status = "success"
	}
	metrics.SpeechRequests.WithLabelValues(call.Capability, status, call.ErrorCode).Inc()
	if s.capabilities == nil {
		return
	}
	call.TenantID = meta.TenantID
	call.UserID = meta.UserID
	call.TraceID = meta.TraceID
	call.CreatedAt = time.Now().UTC()
	if call.LatencyMS == 0 {
		call.LatencyMS = 1
	}
	ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
	defer cancel()
	if err := s.capabilities.Record(ctx, call); err != nil {
		s.logger.Warn("record speech capability call failed", "error", err)
	}
}

func (s *Service) recordResult(
	meta Meta, operation, model string, started time.Time, status int,
	code, billingUnit string, units int64,
) {
	state := "success"
	if status >= 400 {
		state = "error"
	}
	s.record(meta, capability.Call{
		Capability: operation, Route: "offline", Model: model, Status: state,
		HTTPStatus: status, ErrorCode: code,
		LatencyMS: time.Since(started).Milliseconds(), TraceID: meta.TraceID,
		BillableUnits: units, BillingUnit: billingUnit,
	})
}

func (s *Service) releaseSpeech(release func()) {
	release()
	s.observeQueue()
}

func (s *Service) observeQueue() {
	active, pending := s.governor.Snapshot()
	metrics.SpeechActive.Set(float64(active))
	metrics.SpeechPending.Set(float64(pending))
}

func (s *Service) reserveQuota(
	w http.ResponseWriter, r *http.Request, meta Meta, operation string, started time.Time,
) bool {
	allowed, err := s.quota.Allow(r.Context(), meta.TenantID)
	if err != nil {
		s.recordResult(meta, operation, "", started, http.StatusServiceUnavailable,
			CodeCapabilityUnavailable, "", 0)
		writeSpeechError(w, Unavailable("speech quota service is unavailable"), meta.TraceID)
		return false
	}
	if !allowed {
		s.recordResult(meta, operation, "", started, http.StatusTooManyRequests,
			CodeQuotaExceeded, "", 0)
		writeSpeechError(w, APIError(CodeQuotaExceeded,
			"tenant monthly speech request quota exceeded", false, http.StatusTooManyRequests),
			meta.TraceID)
		return false
	}
	return true
}

func decodeJSON(w http.ResponseWriter, r *http.Request, out any) error {
	r.Body = http.MaxBytesReader(w, r.Body, 1<<20)
	decoder := json.NewDecoder(r.Body)
	decoder.DisallowUnknownFields()
	if err := decoder.Decode(out); err != nil {
		return errors.New("invalid JSON request")
	}
	return nil
}

func writeSpeechError(w http.ResponseWriter, err error, traceID string) {
	var se *Error
	if errors.As(err, &se) {
		se.TraceID = traceID
	}
	status, body := errorEnvelope(err)
	w.Header().Set("Content-Type", "application/json; charset=utf-8")
	w.WriteHeader(status)
	_, _ = w.Write(body)
}

func writeJSON(w http.ResponseWriter, status int, value any) {
	w.Header().Set("Content-Type", "application/json; charset=utf-8")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(value)
}

func providerName(provider Provider) string {
	if provider == nil {
		return "none"
	}
	return provider.Name()
}

func providerASRModel(provider Provider) string {
	if provider == nil {
		return ""
	}
	return provider.ASRModel()
}

func providerTTSModel(provider Provider) string {
	if provider == nil {
		return ""
	}
	return provider.TTSModel()
}

func providerASRReady(provider Provider) bool {
	return provider != nil && provider.ASRReady()
}

func providerTTSReady(provider Provider) bool {
	return provider != nil && provider.TTSReady()
}

func speechErrorStatus(err error) (int, string) {
	var se *Error
	if errors.As(err, &se) {
		return se.HTTP, se.Code
	}
	return http.StatusServiceUnavailable, CodeCapabilityUnavailable
}
