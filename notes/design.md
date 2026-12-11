# Notes on the author's deployment

Facts about the environment scuttle was built for, and the reasons they gave for parts of [DESIGN.md](../DESIGN.md). The design reads without these notes. Checked 2026-12-11 unless stated otherwise.

## Trigger

- The operator triggers from an iPhone with two Shortcuts (KILL / OK) that call the Cloudflare API with "Get Contents of URL". The phone is not always connected to the VPN (NetBird), so the trigger has to work from the mobile network directly. This is the origin of the operating constraints in DESIGN.md §1 and the bearer-token requirement (iOS Shortcuts cannot present client certificates).

## Hosts

| Host | What it holds | Hooks |
|---|---|---|
| Home media server | LUKS2-encrypted media disk; S3-compatible storage with SSE-KMS and a photo library on it | `luks-close` (kills the containers that use the volume, unmounts it, closes the mapping) |
| Vault VPS | HashiCorp Vault, the KMS for the S3 storage's keys. Vault is not auto-unsealed | `vault-seal` (seal API, `docker stop` as fallback). The Vault listener is bound to the VPN address only, so the hook uses that address, not 127.0.0.1 |
| Other hosts | Nothing sensitive, but on the same network | none |

- The hooks live in the separate `scuttle-hooks` repository; the node-specific values are in each host's `config.toml`.
- Until the Python rewrite, the per-host steps were `profiles/local-media-server.sh` and `profiles/vps-hashicorp-vault.sh` in this repository (removed in c2e1eb2).
- The self-hosted VPS was not considered reliable enough to carry the trigger, which is why DESIGN.md §2 forbids self-hosted servers on the trigger path.

## Deployment

- Hosts are Debian / Ubuntu and are provisioned with personal Ansible playbooks (`ansible-localserver-setup`, `ansible-vps-setup`).
- Secrets are rendered at boot by `secrets-render` from a SOPS repository into `/run/secrets/<stack>/` (tmpfs). The read token and the Vault seal token are expected to come from there, which is why DESIGN.md §6.1 re-reads `read_token_file` on every poll and tolerates a file that appears after the agent starts.
- The flag record shares a zone with other records, some of them proxied. DESIGN.md §10 describes what a leaked read token exposes in that situation.
- Ubuntu's default `kernel.sysrq` is 176 and Debian's is 438; both allow the SysRq keys scuttle uses.
