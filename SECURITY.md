# Security and data handling

Use a private Linux lab and synthetic cameras for evaluation. Keep Manager on loopback. Do not forward its port publicly. Browser access uses a single operator key with full site access. Connector bearer tokens are site-specific. The demo starts fresh each time.

- Keep the archive, queue, operator key, pairing codes and camera configuration outside version control. Local files can contain plaintext credentials and identifiable video. Use dedicated private directories.
- Revoking a site stops new uploads using its old token. It does not erase the local camera queue or archived footage. See the [operator guide](nvision-manager/README.md#manage-credentials-and-inspect-health).
- The temporary demo removes state on normal exit. A crash or power loss may leave a private temporary directory. Inspect it before disposal.
- Use maintained FFmpeg packages and a non-root account. The lab assumes trusted test feeds. Never submit actual camera URLs, keys, video or operator screenshots with personal information.

For sensitive findings, use GitHub private vulnerability reporting if enabled. Otherwise open a public issue requesting a private contact channel without including sensitive details.
