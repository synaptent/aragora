# Aragora Security Portal

This page lists the security features in Aragora, what has been assessed, and how to report a vulnerability.

---

## Compliance Status

| Framework | Status |
|-----------|--------|
| SOC 2 | Not certified. Aragora has not been audited for SOC 2 and has no report to share |
| GDPR | Not assessed by an outside party |
| CCPA | Not assessed by an outside party |
| HIPAA | Not assessed by an outside party |

[Compliance](COMPLIANCE.md) maps features to these frameworks. The mapping is a working document, not a certification.

---

## Security Features

| Feature | What the code provides |
|---------|------------------------|
| Encryption of stored secrets | AES-256-GCM for secrets such as webhook secrets and MFA secrets. A production server needs an encryption key to start |
| TLS | TLS 1.2 or newer when the server is set up with a certificate |
| Multi-factor authentication | TOTP with backup codes. A server can require it for administrators |
| Single sign-on | OIDC and SAML 2.0 |
| API keys and JWT sign-in | Access tokens last 24 hours by default (`ARAGORA_JWT_EXPIRY_HOURS`) |
| Role-based access control | A person's role in an organization sets which actions they may take |
| Audit logging | Entries in the audit log are linked in a hash chain |
| Rate limiting | Per-endpoint limits with configurable thresholds |

On your own server, you choose the host, the network, the certificate, the backups and the region.

---

## Secure Development

| Practice | Where |
|----------|-------|
| Static analysis | CodeQL and Bandit in `.github/workflows/security.yml` |
| Dependency scanning | `pip-audit` and `npm audit` in the same workflow |
| Secret detection | Gitleaks as a pre-commit hook |

---

## Reporting a Vulnerability

[Report it privately on GitHub](https://github.com/synaptent/aragora/security/advisories/new) (needs a GitHub account). Please don't open a public issue. See the [security policy](https://github.com/synaptent/aragora/blob/main/SECURITY.md) for what to include and what to expect.

---

## Privacy

See the [Privacy Policy](PRIVACY_POLICY.md) for what is collected, how long it is kept, and how to ask for access, correction or deletion.

---

## Related Policies

These describe how Aragora intends to work. They are not evidence of an audit.

- [Data Residency](DATA_RESIDENCY.md)
- [Data Classification](DATA_CLASSIFICATION.md)
- [Breach Notification SLA](BREACH_NOTIFICATION_SLA.md)
- [Disaster Recovery Plan](DISASTER_RECOVERY.md)
- [Vendor Risk Assessment](VENDOR_RISK_ASSESSMENT.md)

---

*Last updated: January 2027*
