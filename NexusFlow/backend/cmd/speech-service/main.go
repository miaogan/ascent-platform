package main

import (
	"context"
	"net/http"
	"os"
	"os/signal"
	"strings"
	"syscall"
	"time"

	"github.com/nexusflow/nexusflow/backend/internal/asset"
	"github.com/nexusflow/nexusflow/backend/internal/capability"
	"github.com/nexusflow/nexusflow/backend/internal/config"
	"github.com/nexusflow/nexusflow/backend/internal/platform/httpserver"
	"github.com/nexusflow/nexusflow/backend/internal/platform/log"
	"github.com/nexusflow/nexusflow/backend/internal/speech"
	"github.com/nexusflow/nexusflow/backend/internal/store"
)

func main() {
	cfg := config.MustLoad()
	logger := log.New("speech-service")
	if cfg.IsProd() && strings.TrimSpace(cfg.SpeechServiceToken) == "" {
		logger.Error("SPEECH_SERVICE_TOKEN is required in production")
		os.Exit(1)
	}

	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()

	objects, err := store.NewLocalObjectStore(cfg.ObjectStoreDir, cfg.ObjectStoreBase)
	if err != nil {
		logger.Error("init object store", "error", err)
		os.Exit(1)
	}
	assetStore, err := asset.NewStore(cfg.AssetDriver, cfg.AssetDatabaseURL)
	if err != nil {
		if cfg.IsProd() {
			logger.Error("init asset store", "error", err)
			os.Exit(1)
		}
		logger.Warn("asset store unavailable, falling back to memory", "error", err)
		assetStore = asset.NewMemoryStore()
	}
	defer assetStore.Close()

	capabilityStore, err := capability.NewStore(
		cfg.CapabilityDriver, cfg.CapabilityDatabaseURL, cfg.CapabilityRetentionDays,
	)
	if err != nil {
		if cfg.IsProd() {
			logger.Error("init capability store", "error", err)
			os.Exit(1)
		}
		logger.Warn("capability store unavailable, falling back to memory", "error", err)
		capabilityStore = capability.NewMemoryStore(cfg.CapabilityRetentionDays)
	}
	defer capabilityStore.Close()
	voiceStore, err := speech.NewVoiceStore(cfg.AssetDriver, cfg.AssetDatabaseURL)
	if err != nil {
		if cfg.IsProd() {
			logger.Error("init voice store", "error", err)
			os.Exit(1)
		}
		logger.Warn("voice store unavailable, falling back to memory", "error", err)
		voiceStore = speech.NewMemoryVoiceStore()
	}
	defer voiceStore.Close()

	legacyProvider := speech.NewOpenAIProvider(speech.OpenAIConfig{
		ASRBaseURL: cfg.SpeechASRBaseURL, ASRAPIKey: cfg.SpeechASRAPIKey,
		TTSBaseURL: cfg.SpeechTTSBaseURL, TTSAPIKey: cfg.SpeechTTSAPIKey,
		ASRModel: cfg.SpeechASRModel, TTSModel: cfg.SpeechTTSModel,
		Timeout: cfg.SpeechProviderTimeout,
	})
	engineToken := cfg.SpeechVoiceEngineToken
	if engineToken == "" {
		engineToken = cfg.SpeechServiceToken
	}
	dispatcher := speech.NewVoiceDispatcher(
		assetStore, objects, speech.VoiceDispatcherConfig{
			Endpoints: map[string]speech.VoiceEngineEndpoint{
				speech.VoiceEngineVoxCPM2: {
					URL: cfg.SpeechVoiceVoxCPMURL, Token: engineToken,
				},
				speech.VoiceEngineCosyVoice: {
					URL: cfg.SpeechVoiceCosyVoiceURL, Token: engineToken,
				},
				speech.VoiceEngineRVC: {
					URL: cfg.SpeechVoiceRVCURL, Token: engineToken,
				},
			},
			Timeout: cfg.SpeechVoiceEngineTimeout,
		},
	)
	provider := &speech.RoutedProvider{Legacy: legacyProvider, Voice: dispatcher}
	quota, err := speech.NewRequestQuota(
		cfg.SpeechQuotaDriver, cfg.RedisAddr, cfg.SpeechQuotaPrefix,
		cfg.SpeechMonthlyRequests,
	)
	if err != nil {
		if cfg.IsProd() {
			logger.Error("init speech quota", "error", err)
			os.Exit(1)
		}
		logger.Warn("speech quota unavailable, using process-local quota", "error", err)
		quota = speech.NewMemoryQuota(cfg.SpeechMonthlyRequests)
	}
	defer quota.Close()
	service := speech.NewService(assetStore, objects, provider, capabilityStore, logger, speech.ServiceConfig{
		ServiceToken: cfg.SpeechServiceToken, RequestTimeout: cfg.SpeechRequestTimeout,
		MaxConcurrency: cfg.SpeechMaxConcurrency, MaxPending: cfg.SpeechMaxPending,
		Quota: quota, Voices: voiceStore,
		Trainer: speech.NewHTTPVoiceTrainer(
			cfg.SpeechVoiceTrainingURL, engineToken, cfg.SpeechVoiceTrainingTimeout,
		).WithAssets(assetStore, objects),
	})
	if !provider.ASRReady() {
		logger.Warn("ASR provider is not configured; ASR will fail closed")
	}
	if !provider.TTSReady() {
		logger.Warn("TTS provider is not configured; TTS will fail closed")
	}
	logger.Info("speech providers checked",
		"asr_ready", provider.ASRReady(), "tts_ready", provider.TTSReady(),
		"asr_model", provider.ASRModel(), "tts_model", provider.TTSModel(),
		"voxcpm2_worker", dispatcher.Configured(speech.VoiceEngineVoxCPM2),
		"cosyvoice_worker", dispatcher.Configured(speech.VoiceEngineCosyVoice),
		"rvc_worker", dispatcher.Configured(speech.VoiceEngineRVC),
		"max_concurrency", cfg.SpeechMaxConcurrency, "max_pending", cfg.SpeechMaxPending)

	srv := &http.Server{
		Addr:              cfg.SpeechHTTPAddr,
		Handler:           service.Handler(),
		ReadHeaderTimeout: 5 * time.Second,
	}
	if err := httpserver.Serve(ctx, srv, logger); err != nil {
		logger.Error("speech service stopped", "error", err)
		os.Exit(1)
	}
}
