package speech

import (
	"encoding/binary"
	"io"
)

const (
	minVoiceReferenceBytes      = 1024
	minVoiceReferenceDurationMS = int64(500)
	maxVoiceReferenceDurationMS = int64(30_000)
)

// inspectVoiceReference applies the shared reference-audio gate. WAV duration
// is measured from the authoritative fmt/data chunks. Other accepted formats
// receive a minimum-body check because duration probing requires an external
// codec; format detection remains fail-closed at upload.
func inspectVoiceReference(data []byte, contentType string) (int64, *Error) {
	if len(data) < minVoiceReferenceBytes {
		return 0, VoiceProfileError(
			CodeVoiceInvalidReference, "reference audio is too small to be a usable sample",
		)
	}
	if contentType != "audio/wav" {
		return 0, nil
	}
	durationMS, ok := wavDurationMS(data)
	if !ok {
		return 0, VoiceProfileError(CodeVoiceInvalidReference, "reference WAV is malformed")
	}
	if durationMS < minVoiceReferenceDurationMS {
		return 0, VoiceProfileError(
			CodeVoiceInvalidReference, "reference audio must be at least 0.5 seconds",
		)
	}
	if durationMS > maxVoiceReferenceDurationMS {
		return 0, VoiceProfileError(
			CodeVoiceInvalidReference, "reference audio must be no longer than 30 seconds",
		)
	}
	return durationMS, nil
}

func readVoiceReference(reader io.Reader) ([]byte, error) {
	return io.ReadAll(io.LimitReader(reader, int64(50<<20)+1))
}

func wavDurationMS(data []byte) (int64, bool) {
	if len(data) < 44 || string(data[:4]) != "RIFF" || string(data[8:12]) != "WAVE" {
		return 0, false
	}
	var byteRate uint32
	var dataSize uint32
	for pos := 12; pos+8 <= len(data); {
		id := string(data[pos : pos+4])
		size := binary.LittleEndian.Uint32(data[pos+4 : pos+8])
		body := pos + 8
		end := body + int(size)
		if end < body || end > len(data) {
			return 0, false
		}
		switch id {
		case "fmt ":
			if size < 16 || body+16 > len(data) {
				return 0, false
			}
			byteRate = binary.LittleEndian.Uint32(data[body+8 : body+12])
		case "data":
			dataSize = size
		}
		pos = end + int(size&1)
	}
	if byteRate == 0 || dataSize == 0 {
		return 0, false
	}
	return int64(dataSize) * 1000 / int64(byteRate), true
}
