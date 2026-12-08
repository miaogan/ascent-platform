package workflow

import (
	"context"
	"fmt"
	"strings"

	"github.com/nexusflow/nexusflow/backend/internal/speech"
)

// ASRNode transcribes a tenant-owned audio asset. The authored DAG contains
// only an asset ID or a reference to one; raw audio never enters context.
type ASRNode struct {
	Client *speech.Client
}

func (ASRNode) Type() string { return "asr" }

func (n ASRNode) Run(
	ctx context.Context, ec *ExecutionContext, config map[string]any,
) (map[string]any, error) {
	if n.Client == nil || !n.Client.Ready() {
		return nil, fmt.Errorf("%s: speech service is not configured", speech.CodeCapabilityUnavailable)
	}
	assetID := contextString(ec, "asset_id")
	if from := configString(config, "asset_id_from"); from != "" {
		assetID = contextString(ec, from)
	}
	if assetID == "" {
		assetID = configString(config, "asset_id")
	}
	if strings.TrimSpace(assetID) == "" {
		return nil, fmt.Errorf("asr node requires input.asset_id, config.asset_id_from or config.asset_id")
	}
	out, err := n.Client.Transcribe(ctx, speechMeta(ec), speech.ASRRequest{
		AssetID: assetID, Language: configString(config, "language"),
		Prompt: configString(config, "prompt"), Priority: configString(config, "priority"),
	})
	if err != nil {
		return nil, fmt.Errorf("asr node: %w", err)
	}
	return map[string]any{
		"text": out.Text, "language": out.Language, "asset_id": out.AssetID,
		"model": out.Model, "provider": out.Provider, "duration_ms": out.DurationMS,
		"device": out.Device, "provider_ms": out.ProviderMS,
		"audio_seconds": out.AudioSeconds, "billable_units": out.BillableUnits,
		"billing_unit": out.BillingUnit, "trace_id": out.TraceID,
	}, nil
}

// TTSNode synthesizes offline audio and returns only the resulting asset ID.
type TTSNode struct {
	Client *speech.Client
}

func (TTSNode) Type() string { return "tts" }

func (n TTSNode) Run(
	ctx context.Context, ec *ExecutionContext, config map[string]any,
) (map[string]any, error) {
	if n.Client == nil || !n.Client.Ready() {
		return nil, fmt.Errorf("%s: speech service is not configured", speech.CodeCapabilityUnavailable)
	}
	text := resolveTemplate(ec, configString(config, "text"))
	if text == "" {
		if from := configString(config, "text_from"); from != "" {
			text = contextString(ec, from)
		}
	}
	if text == "" {
		text = contextString(ec, "text")
	}
	if strings.TrimSpace(text) == "" {
		return nil, fmt.Errorf("tts node requires config.text, config.text_from or input.text")
	}
	out, err := n.Client.Synthesize(ctx, speechMeta(ec), speech.TTSRequest{
		Text: text, Voice: configString(config, "voice"), Format: configString(config, "format"),
		Speed: floatConfig(config, "speed", 0), Priority: configString(config, "priority"),
	})
	if err != nil {
		return nil, fmt.Errorf("tts node: %w", err)
	}
	return map[string]any{
		"asset_id": out.AssetID, "content_type": out.ContentType, "size_bytes": out.SizeBytes,
		"model": out.Model, "voice": out.Voice, "provider": out.Provider,
		"device":     out.Device,
		"latency_ms": out.LatencyMS, "billable_units": out.BillableUnits,
		"billing_unit": out.BillingUnit, "trace_id": out.TraceID,
	}, nil
}

func speechMeta(ec *ExecutionContext) speech.Meta {
	meta := ec.Meta()
	return speech.Meta{
		TenantID: meta.TenantID, UserID: meta.UserID,
		TraceID: meta.TraceID, RequestID: ec.RunID(),
	}
}
