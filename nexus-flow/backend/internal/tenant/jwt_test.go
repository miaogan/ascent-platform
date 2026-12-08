package tenant

import (
	"encoding/json"
	"strings"
	"testing"
	"time"
)

func TestSandboxTokenCarriesScopeAndCannotBeUsedAsAccessToken(t *testing.T) {
	principal := Principal{TenantID: "t1", UserID: "u1"}

	raw, err := IssueSandboxToken(
		"secret", principal, []string{"kb-index-1"}, []string{"search.query"}, time.Minute,
	)
	if err != nil {
		t.Fatalf("issue sandbox token: %v", err)
	}

	info, err := ParseSandboxToken("secret", raw)
	if err != nil {
		t.Fatalf("parse sandbox token: %v", err)
	}
	if info.TenantID != "t1" || info.UserID != "u1" {
		t.Fatalf("unexpected principal: %+v", info.Principal)
	}
	if len(info.KBIDs) != 1 || info.KBIDs[0] != "kb-index-1" {
		t.Fatalf("unexpected kb scope: %+v", info.KBIDs)
	}
	if len(info.Tools) != 1 || info.Tools[0] != "search.query" {
		t.Fatalf("unexpected tool scope: %+v", info.Tools)
	}

	if _, err := ParseTokenInfo("secret", raw, TokenTypeAccess); err == nil {
		t.Fatal("sandbox token must not be accepted as an access token")
	}
}

func TestSandboxTokenRejectsWrongSecret(t *testing.T) {
	raw, err := IssueSandboxToken(
		"secret", Principal{TenantID: "t1", UserID: "u1"}, nil, nil, time.Minute,
	)
	if err != nil {
		t.Fatalf("issue sandbox token: %v", err)
	}
	if _, err := ParseSandboxToken("other", raw); err == nil {
		t.Fatal("expected signature verification failure")
	}
}

func TestRS256SignVerifyAndJWKS(t *testing.T) {
	privateKey, material, err := GenerateKeyMaterial()
	if err != nil {
		t.Fatalf("generate key: %v", err)
	}
	verifier, err := NewVerifier([]KeyMaterial{material})
	if err != nil {
		t.Fatalf("new verifier: %v", err)
	}
	signer, err := NewSigner(privateKey, material.KID, verifier)
	if err != nil {
		t.Fatalf("new signer: %v", err)
	}
	raw, err := signer.IssueToken(Principal{
		TenantID: "code_learning", UserID: "u1",
		Permissions: []string{"search:use"}, PwdVersion: 3,
	}, time.Minute)
	if err != nil {
		t.Fatalf("issue token: %v", err)
	}
	info, err := verifier.ParseTokenInfo(raw, TokenTypeAccess)
	if err != nil {
		t.Fatalf("verify token: %v", err)
	}
	if info.UserID != "u1" || info.PwdVersion != 3 || info.ID == "" {
		t.Fatalf("unexpected token info: %+v", info)
	}

	body, err := verifier.JWKS()
	if err != nil {
		t.Fatalf("JWKS: %v", err)
	}
	if strings.Contains(string(body), "PRIVATE") {
		t.Fatalf("JWKS unexpectedly contains private material: %s", body)
	}
	var jwks struct {
		Keys []map[string]string `json:"keys"`
	}
	if err := json.Unmarshal(body, &jwks); err != nil {
		t.Fatalf("decode JWKS: %v", err)
	}
	if len(jwks.Keys) != 1 || jwks.Keys[0]["kid"] != material.KID ||
		jwks.Keys[0]["alg"] != "RS256" || jwks.Keys[0]["n"] == "" {
		t.Fatalf("unexpected JWKS: %+v", jwks)
	}
	if _, leaked := jwks.Keys[0]["d"]; leaked {
		t.Fatalf("JWKS contains private exponent: %+v", jwks.Keys[0])
	}
}

func TestRS256RotationKeepsPreviousTokensValid(t *testing.T) {
	privateA, materialA, err := GenerateKeyMaterial()
	if err != nil {
		t.Fatalf("generate A: %v", err)
	}
	privateB, materialB, err := GenerateKeyMaterial()
	if err != nil {
		t.Fatalf("generate B: %v", err)
	}
	verifier, err := NewVerifier([]KeyMaterial{materialA, materialB})
	if err != nil {
		t.Fatalf("new verifier: %v", err)
	}
	signerA, err := NewSigner(privateA, materialA.KID, verifier)
	if err != nil {
		t.Fatalf("signer A: %v", err)
	}
	signerB, err := NewSigner(privateB, materialB.KID, verifier)
	if err != nil {
		t.Fatalf("signer B: %v", err)
	}
	oldToken, err := signerA.IssueToken(Principal{
		TenantID: "code_learning", UserID: "u1",
	}, time.Minute)
	if err != nil {
		t.Fatalf("issue old token: %v", err)
	}
	newToken, err := signerB.IssueToken(Principal{
		TenantID: "code_learning", UserID: "u1",
	}, time.Minute)
	if err != nil {
		t.Fatalf("issue new token: %v", err)
	}
	if _, err := verifier.ParseTokenInfo(oldToken, TokenTypeAccess); err != nil {
		t.Fatalf("old token rejected during rotation: %v", err)
	}
	if _, err := verifier.ParseTokenInfo(newToken, TokenTypeAccess); err != nil {
		t.Fatalf("new token rejected: %v", err)
	}

	privateC, materialC, err := GenerateKeyMaterial()
	if err != nil {
		t.Fatalf("generate C: %v", err)
	}
	verifierB, err := NewVerifier([]KeyMaterial{materialB})
	if err != nil {
		t.Fatalf("single-key verifier: %v", err)
	}
	verifierAll, err := NewVerifier([]KeyMaterial{materialA, materialB, materialC})
	if err != nil {
		t.Fatalf("all-key verifier: %v", err)
	}
	signerC, err := NewSigner(privateC, materialC.KID, verifierAll)
	if err != nil {
		t.Fatalf("signer C: %v", err)
	}
	unknownToken, err := signerC.IssueToken(Principal{
		TenantID: "code_learning", UserID: "u1",
	}, time.Minute)
	if err != nil {
		t.Fatalf("issue unknown token: %v", err)
	}
	if _, err := verifierB.ParseTokenInfo(unknownToken, TokenTypeAccess); err == nil {
		t.Fatal("verifier accepted a token signed by an unknown kid")
	}
	if materialC.KID == materialA.KID || materialC.KID == materialB.KID {
		t.Fatal("generated key ids must be unique")
	}
}

func TestRS256VerifierRejectsHMACAlgorithms(t *testing.T) {
	_, material, err := GenerateKeyMaterial()
	if err != nil {
		t.Fatalf("generate key: %v", err)
	}
	verifier, err := NewVerifier([]KeyMaterial{material})
	if err != nil {
		t.Fatalf("new verifier: %v", err)
	}
	legacy, err := IssueToken("shared-secret", Principal{
		TenantID: "code_learning", UserID: "u1",
	}, time.Minute)
	if err != nil {
		t.Fatalf("issue legacy token: %v", err)
	}
	if _, err := verifier.ParseTokenInfo(legacy, TokenTypeAccess); err == nil {
		t.Fatal("RS256 verifier must reject HS256 tokens")
	}
}
