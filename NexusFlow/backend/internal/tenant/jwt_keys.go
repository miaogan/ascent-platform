package tenant

import (
	"crypto/rand"
	"crypto/rsa"
	"crypto/sha256"
	"crypto/x509"
	"encoding/base64"
	"encoding/json"
	"encoding/pem"
	"errors"
	"fmt"
	"math/big"
	"os"
	"strings"
	"time"

	"github.com/golang-jwt/jwt/v5"
	"github.com/google/uuid"
)

const (
	signingAlgorithmRS256 = "RS256"
	signingAlgorithmHS256 = "HS256"
)

// KeyMaterial is one public verification key in the deployment key set.
// Keeping more than the active key in the file makes signing-key rotation a
// no-downtime rolling change: verifiers learn the next public key before auth
// starts signing with it, and retain the previous key until old tokens expire.
type KeyMaterial struct {
	KID string `json:"kid"`
	PEM string `json:"pem"`
}

type publicKeySetFile struct {
	Keys []KeyMaterial `json:"keys"`
}

type verificationKey struct {
	kid string
	key *rsa.PublicKey
}

// Verifier verifies RS256 access, refresh and sandbox tokens against a
// static key set loaded before the process starts listening. Production has no
// HMAC fallback.
type Verifier struct {
	keys []verificationKey
}

// LoadVerifierFile loads the public key set mounted into every token verifier.
func LoadVerifierFile(path string) (*Verifier, error) {
	raw, err := os.ReadFile(strings.TrimSpace(path))
	if err != nil {
		return nil, fmt.Errorf("read JWT public keys: %w", err)
	}
	var material publicKeySetFile
	if err := json.Unmarshal(raw, &material); err != nil {
		return nil, fmt.Errorf("decode JWT public keys: %w", err)
	}
	return NewVerifier(material.Keys)
}

// NewVerifier parses and validates a non-empty set of RSA public keys.
func NewVerifier(material []KeyMaterial) (*Verifier, error) {
	if len(material) == 0 {
		return nil, errors.New("JWT public key set is empty")
	}
	v := &Verifier{keys: make([]verificationKey, 0, len(material))}
	seen := make(map[string]struct{}, len(material))
	for _, item := range material {
		kid := strings.TrimSpace(item.KID)
		if kid == "" {
			return nil, errors.New("JWT public key kid is empty")
		}
		if _, exists := seen[kid]; exists {
			return nil, fmt.Errorf("duplicate JWT public key kid %q", kid)
		}
		key, err := parseRSAPublicKey([]byte(item.PEM))
		if err != nil {
			return nil, fmt.Errorf("parse JWT public key %q: %w", kid, err)
		}
		seen[kid] = struct{}{}
		v.keys = append(v.keys, verificationKey{kid: kid, key: key})
	}
	return v, nil
}

// ParseTokenInfo verifies an RS256 token, requires a matching kid, and returns
// the same principal/revocation metadata as the legacy parser.
func (v *Verifier) ParseTokenInfo(raw, expected string) (TokenInfo, error) {
	if v == nil {
		return TokenInfo{}, errors.New("JWT verifier is not configured")
	}
	claims := &Claims{}
	tok, err := jwt.ParseWithClaims(raw, claims, func(t *jwt.Token) (any, error) {
		if t.Method != jwt.SigningMethodRS256 {
			return nil, errors.New("unexpected signing method")
		}
		kid, _ := t.Header["kid"].(string)
		if strings.TrimSpace(kid) == "" {
			return nil, errors.New("missing key id")
		}
		for _, candidate := range v.keys {
			if candidate.kid == kid {
				return candidate.key, nil
			}
		}
		return nil, errors.New("unknown key id")
	}, jwt.WithExpirationRequired(), jwt.WithValidMethods([]string{signingAlgorithmRS256}))
	if err != nil {
		return TokenInfo{}, err
	}
	if !tok.Valid {
		return TokenInfo{}, errors.New("invalid token")
	}
	return tokenInfoFromClaims(claims, expected)
}

// JWKS renders the public key set in RFC 7517 form. Private material is never
// part of a Verifier and therefore cannot be exposed by this endpoint.
func (v *Verifier) JWKS() ([]byte, error) {
	if v == nil || len(v.keys) == 0 {
		return nil, errors.New("JWT verifier is not configured")
	}
	keys := make([]map[string]string, 0, len(v.keys))
	for _, item := range v.keys {
		keys = append(keys, map[string]string{
			"kty": "RSA",
			"use": "sig",
			"alg": signingAlgorithmRS256,
			"kid": item.kid,
			"n":   base64.RawURLEncoding.EncodeToString(item.key.N.Bytes()),
			"e": base64.RawURLEncoding.EncodeToString(
				big.NewInt(int64(item.key.E)).Bytes(),
			),
		})
	}
	return json.Marshal(map[string]any{"keys": keys})
}

// Signer owns the RSA private key. Only auth-service and the single-process
// development binary construct one; every other service receives only public
// key material.
type Signer struct {
	key      *rsa.PrivateKey
	kid      string
	verifier *Verifier
}

// LoadSigner loads the private key used by auth-service and pairs it with the
// deployment verifier so tokens issued with the active kid are self-validating.
func LoadSigner(path, kid string, verifier *Verifier) (*Signer, error) {
	raw, err := os.ReadFile(strings.TrimSpace(path))
	if err != nil {
		return nil, fmt.Errorf("read JWT signing key: %w", err)
	}
	key, err := parseRSAPrivateKey(raw)
	if err != nil {
		return nil, fmt.Errorf("parse JWT signing key: %w", err)
	}
	return NewSigner(key, kid, verifier)
}

// NewSigner validates that kid is present in the public verifier before it can
// issue a token that no business service is able to verify.
func NewSigner(key *rsa.PrivateKey, kid string, verifier *Verifier) (*Signer, error) {
	if key == nil {
		return nil, errors.New("JWT signing key is empty")
	}
	kid = strings.TrimSpace(kid)
	if kid == "" {
		return nil, errors.New("JWT active kid is empty")
	}
	if verifier == nil {
		return nil, errors.New("JWT verifier is not configured")
	}
	for _, item := range verifier.keys {
		if item.kid == kid {
			if item.key.N.Cmp(key.PublicKey.N) != 0 || item.key.E != key.PublicKey.E {
				return nil, errors.New("JWT signing key does not match the active public key")
			}
			return &Signer{key: key, kid: kid, verifier: verifier}, nil
		}
	}
	return nil, fmt.Errorf("JWT active kid %q is absent from the public key set", kid)
}

func (s *Signer) ParseTokenInfo(raw, expected string) (TokenInfo, error) {
	if s == nil || s.verifier == nil {
		return TokenInfo{}, errors.New("JWT signer is not configured")
	}
	return s.verifier.ParseTokenInfo(raw, expected)
}

// IssueToken mints a signed access token with the configured kid.
func (s *Signer) IssueToken(p Principal, ttl time.Duration) (string, error) {
	return s.issue(p, ttl, TokenTypeAccess)
}

// IssueRefreshToken mints a signed refresh token with the configured kid.
func (s *Signer) IssueRefreshToken(p Principal, ttl time.Duration) (string, error) {
	return s.issue(p, ttl, TokenTypeRefresh)
}

// IssueSandboxToken mints a short-lived sandbox token with the configured kid.
func (s *Signer) IssueSandboxToken(
	p Principal, kbIDs, tools []string, ttl time.Duration,
) (string, error) {
	claims := Claims{
		TenantID:    p.TenantID,
		UserID:      p.UserID,
		Roles:       p.Roles,
		Departments: p.Departments,
		Permissions: []string{"sandbox:callback"},
		KBIDs:       kbIDs,
		Tools:       tools,
		TokenType:   TokenTypeSandbox,
		RegisteredClaims: jwt.RegisteredClaims{
			ID:        uuid.NewString(),
			Subject:   p.UserID,
			ExpiresAt: jwt.NewNumericDate(time.Now().Add(ttl)),
			IssuedAt:  jwt.NewNumericDate(time.Now()),
		},
	}
	tok := jwt.NewWithClaims(jwt.SigningMethodRS256, claims)
	tok.Header["kid"] = s.kid
	return tok.SignedString(s.key)
}

func (s *Signer) issue(p Principal, ttl time.Duration, typ string) (string, error) {
	if s == nil || s.key == nil || s.kid == "" {
		return "", errors.New("JWT signer is not configured")
	}
	claims := Claims{
		TenantID:           p.TenantID,
		UserID:             p.UserID,
		Roles:              p.Roles,
		Departments:        p.Departments,
		Permissions:        p.Permissions,
		TokenType:          typ,
		PwdVersion:         p.PwdVersion,
		MustChangePassword: p.MustChangePassword,
		Email:              p.Email,
		RegisteredClaims: jwt.RegisteredClaims{
			ID:        uuid.NewString(),
			Subject:   p.UserID,
			ExpiresAt: jwt.NewNumericDate(time.Now().Add(ttl)),
			IssuedAt:  jwt.NewNumericDate(time.Now()),
		},
	}
	tok := jwt.NewWithClaims(jwt.SigningMethodRS256, claims)
	tok.Header["kid"] = s.kid
	return tok.SignedString(s.key)
}

func parseRSAPublicKey(raw []byte) (*rsa.PublicKey, error) {
	block, _ := pem.Decode(raw)
	if block == nil {
		return nil, errors.New("PEM block not found")
	}
	if key, err := x509.ParsePKIXPublicKey(block.Bytes); err == nil {
		rsaKey, ok := key.(*rsa.PublicKey)
		if !ok {
			return nil, errors.New("public key is not RSA")
		}
		return rsaKey, nil
	}
	if cert, err := x509.ParseCertificate(block.Bytes); err == nil {
		rsaKey, ok := cert.PublicKey.(*rsa.PublicKey)
		if !ok {
			return nil, errors.New("certificate public key is not RSA")
		}
		return rsaKey, nil
	}
	return nil, errors.New("unsupported public key format")
}

func parseRSAPrivateKey(raw []byte) (*rsa.PrivateKey, error) {
	block, _ := pem.Decode(raw)
	if block == nil {
		return nil, errors.New("PEM block not found")
	}
	if key, err := x509.ParsePKCS8PrivateKey(block.Bytes); err == nil {
		rsaKey, ok := key.(*rsa.PrivateKey)
		if !ok {
			return nil, errors.New("private key is not RSA")
		}
		if err := rsaKey.Validate(); err != nil {
			return nil, err
		}
		return rsaKey, nil
	}
	if key, err := x509.ParsePKCS1PrivateKey(block.Bytes); err == nil {
		if err := key.Validate(); err != nil {
			return nil, err
		}
		return key, nil
	}
	return nil, errors.New("unsupported private key format")
}

// KeyID returns a short, stable identifier for a public key. The helper is
// intentionally public so deployment scripts can name generated key files
// consistently without duplicating thumbprint logic.
func KeyID(key *rsa.PublicKey) string {
	if key == nil {
		return ""
	}
	raw := append(key.N.Bytes(), big.NewInt(int64(key.E)).Bytes()...)
	sum := sha256.Sum256(raw)
	return base64.RawURLEncoding.EncodeToString(sum[:])
}

// GenerateKeyMaterial creates a 2048-bit RSA keypair and its public JSON entry.
// It is used by tests and the local key-rotation helper.
func GenerateKeyMaterial() (*rsa.PrivateKey, KeyMaterial, error) {
	key, err := rsa.GenerateKey(rand.Reader, 2048)
	if err != nil {
		return nil, KeyMaterial{}, err
	}
	der, err := x509.MarshalPKIXPublicKey(&key.PublicKey)
	if err != nil {
		return nil, KeyMaterial{}, err
	}
	return key, KeyMaterial{
		KID: KeyID(&key.PublicKey),
		PEM: string(pem.EncodeToMemory(&pem.Block{Type: "PUBLIC KEY", Bytes: der})),
	}, nil
}
