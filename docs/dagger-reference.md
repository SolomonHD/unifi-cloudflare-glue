# Dagger Reference

Complete reference for all Dagger functions in the `unifi-cloudflare-glue` module.

## Table of Contents

- [Installation](#installation)
- [Configuration Generation](#configuration-generation)
- [Deployment Functions](#deployment-functions)
  - [`deploy`](#deploy) - Unified deployment with selective flags
  - [`destroy`](#destroy) - Resource destruction with selective flags
- [Plan Generation](#plan-generation)
  - [`plan`](#plan) - Generate execution plans with selective flags
- [Testing](#testing)
- [Module Calling Patterns](#module-calling-patterns)
- [CI/CD Integration](#cicd-integration)

## Installation

### Community UniFi provider

Use the [pinned provider bundle](../terraform/providers/ubiquiti-community-unifi/README.md#published-package)
and pass its Linux amd64 ZIP through `--unifi-provider-package` on UniFi
or full-scope `plan`, `deploy`, `destroy`, and `test-integration` calls.
For credential retrieval from migrated remote state, pass the same ZIP to
`get-tunnel-secrets`. The qualified Dagger runtime stages it in a checksum-verified
filesystem mirror. UniFi provider authentication remains a separate Dagger
Secret input.

Use [the migration handoff](unifi-state-handoff.md) before planning with the
converted root on existing UniFi state. For a migrated full-scope plan, see
the [qualified invocation](../README.md#configuration-and-preview).

### Installing the Module

```bash
dagger install github.com/SolomonHD/unifi-cloudflare-glue@v0.3.2
```

> **See [Troubleshooting](troubleshooting.md#dagger-module-errors)** if you encounter module installation or calling issues.

### Version Selection

**Production environments should always pin to specific versions:**

- ✅ **Recommended**: Use `@vX.Y.Z` for production (e.g., `@v0.3.2`)
- ⚠️ **Not recommended**: Avoid `@main` in production (unpredictable changes)

**Finding available versions:**

- Check [GitHub releases](https://github.com/SolomonHD/unifi-cloudflare-glue/releases)
- Review [CHANGELOG.md](../CHANGELOG.md) for version changes
- Test new versions in non-production environments first

### Critical: Parameter Differences

> **⚠️ IMPORTANT:** Remote module users must understand the difference between `--source` and `--kcl-source` parameters.

| Parameter | Purpose | When to Use |
|-----------|---------|-------------|
| `--source=.` | Reads the **module's** KCL files | ❌ Only for local development within this repository |
| `--kcl-source=./your-config` | Reads **your project's** KCL files | ✅ Required when using the module remotely |

**Why this matters:**

- Local development (within this repo): `--source=.` works because it reads the module's own KCL schemas
- Remote usage (from your project): You **must** use `--kcl-source=./your-config` to provide your own KCL configuration
- Using `--source=.` remotely will fail or read the wrong files

## Configuration Generation

### `generate-unifi-config`

Generate UniFi JSON configuration from KCL schemas.

```bash
dagger call generate-unifi-config --source=./kcl export --path=./unifi.json
```

### `generate-cloudflare-config`

Generate Cloudflare JSON configuration from KCL schemas.

```bash
dagger call generate-cloudflare-config --source=./kcl export --path=./cloudflare.json
```

## Deployment Functions

### `deploy`

Unified deployment orchestration for both UniFi DNS and Cloudflare Tunnels.

Deploys in the correct order: UniFi DNS first (creates local DNS), then Cloudflare Tunnels (point to now-resolvable hostnames). Use selective flags (`--unifi-only`, `--cloudflare-only`) to deploy individual components.

**Parameters:**

| Parameter | Required | Description |
|-----------|----------|-------------|
| `--kcl-source` | ✅ | Path to your KCL configuration directory |
| `--unifi-url` | ✅* | UniFi controller URL (e.g., `https://unifi.local:8443`) |
| `--unifi-api-key` | ✅* | UniFi API key (or use username/password) |
| `--cloudflare-token` | ✅* | Cloudflare API token |
| `--cloudflare-account-id` | ✅* | Cloudflare account ID |
| `--zone-name` | ✅* | DNS zone name (e.g., `example.com`) |
| `--unifi-only` | ❌ | Deploy only UniFi DNS resources |
| `--cloudflare-only` | ❌ | Deploy only Cloudflare Tunnel resources |
| `--unifi-insecure` | ❌ | Skip TLS verification (for self-signed certs) |
| `--terraform-version` | ❌ | Terraform version (default: "latest") |
| `--kcl-version` | ❌ | KCL version (default: "latest") |
| `--state-dir` | ❌ | Path for persistent local state |

*Required for full deployment. When using `--unifi-only`, only UniFi parameters are required. When using `--cloudflare-only`, only Cloudflare parameters are required.

**Selective Deployment Flags:**

| Flag | Effect | Required Parameters |
|------|--------|---------------------|
| (none) | Deploy both UniFi and Cloudflare | All UniFi + Cloudflare params |
| `--unifi-only` | Deploy only UniFi DNS | UniFi params only |
| `--cloudflare-only` | Deploy only Cloudflare Tunnels | Cloudflare params only |

> **⚠️ Mutual Exclusion:** `--unifi-only` and `--cloudflare-only` cannot be used together.

**Examples:**

```bash
# Full deployment (UniFi + Cloudflare)
dagger call -m unifi-cloudflare-glue deploy \
    --kcl-source=./kcl \
    --unifi-url=https://unifi.local:8443 \
    --unifi-api-key=env:UNIFI_API_KEY \
    --cloudflare-token=env:CF_TOKEN \
    --cloudflare-account-id=your-account-id \
    --zone-name=example.com

# UniFi-only deployment
dagger call -m unifi-cloudflare-glue deploy \
    --kcl-source=./kcl \
    --unifi-url=https://unifi.local:8443 \
    --unifi-api-key=env:UNIFI_API_KEY \
    --unifi-only

# Cloudflare-only deployment
dagger call -m unifi-cloudflare-glue deploy \
    --kcl-source=./kcl \
    --cloudflare-token=env:CF_TOKEN \
    --cloudflare-account-id=your-account-id \
    --zone-name=example.com \
    --cloudflare-only

# With self-signed certificates (full deployment)
dagger call -m unifi-cloudflare-glue deploy \
    --kcl-source=./kcl \
    --unifi-url=https://192.168.10.1 \
    --unifi-api-key=env:UNIFI_API_KEY \
    --cloudflare-token=env:CF_TOKEN \
    --cloudflare-account-id=your-account-id \
    --zone-name=example.com \
    --unifi-insecure

# With persistent local state
dagger call -m unifi-cloudflare-glue deploy \
    --kcl-source=./kcl \
    --unifi-url=https://unifi.local:8443 \
    --unifi-api-key=env:UNIFI_API_KEY \
    --cloudflare-token=env:CF_TOKEN \
    --cloudflare-account-id=your-account-id \
    --zone-name=example.com \
    --state-dir=./terraform-state
```

### `destroy`

Destroy resources (Cloudflare first, then UniFi).

**⚠️ DESTRUCTIVE OPERATION:** Destroys in reverse order to avoid DNS loops. Use selective flags to destroy only specific components.

**Parameters:**

| Parameter | Required | Description |
|-----------|----------|-------------|
| `--kcl-source` | ✅ | Path to your KCL configuration directory |
| `--unifi-url` | ✅* | UniFi controller URL |
| `--unifi-api-key` | ✅* | UniFi API key |
| `--cloudflare-token` | ✅* | Cloudflare API token |
| `--cloudflare-account-id` | ✅* | Cloudflare account ID |
| `--zone-name` | ✅* | DNS zone name |
| `--unifi-only` | ❌ | Destroy only UniFi DNS resources |
| `--cloudflare-only` | ❌ | Destroy only Cloudflare Tunnel resources |
| `--state-dir` | ❌ | Path for persistent local state |

*Required parameters depend on selective flags used. See table below.

**Selective Destruction:**

| Flag | Effect | Required Parameters |
|------|--------|---------------------|
| (none) | Destroy both UniFi and Cloudflare | All UniFi + Cloudflare params |
| `--unifi-only` | Destroy only UniFi DNS | UniFi params only |
| `--cloudflare-only` | Destroy only Cloudflare Tunnels | Cloudflare params only |

> **⚠️ Mutual Exclusion:** `--unifi-only` and `--cloudflare-only` cannot be used together.

**Examples:**

```bash
# Destroy all resources (full destruction)
dagger call -m unifi-cloudflare-glue destroy \
    --kcl-source=./kcl \
    --unifi-url=https://unifi.local:8443 \
    --unifi-api-key=env:UNIFI_API_KEY \
    --cloudflare-token=env:CF_TOKEN \
    --cloudflare-account-id=your-account-id \
    --zone-name=example.com

# Destroy only UniFi resources
dagger call -m unifi-cloudflare-glue destroy \
    --kcl-source=./kcl \
    --unifi-url=https://unifi.local:8443 \
    --unifi-api-key=env:UNIFI_API_KEY \
    --unifi-only

# Destroy only Cloudflare resources
dagger call -m unifi-cloudflare-glue destroy \
    --kcl-source=./kcl \
    --cloudflare-token=env:CF_TOKEN \
    --cloudflare-account-id=your-account-id \
    --zone-name=example.com \
    --cloudflare-only

# With persistent local state (must use same state-dir as deploy)
dagger call -m unifi-cloudflare-glue destroy \
    --kcl-source=./kcl \
    --unifi-url=https://unifi.local:8443 \
    --unifi-api-key=env:UNIFI_API_KEY \
    --cloudflare-token=env:CF_TOKEN \
    --cloudflare-account-id=your-account-id \
    --zone-name=example.com \
    --state-dir=./terraform-state
```

## Plan Generation

### `plan`

Generate Terraform plans without applying changes. Creates execution plans enabling the standard plan → review → apply workflow. Use selective flags to plan individual components.

**Safe default output:**
- Human-readable Terraform plan with sensitive-value redaction
- Aggregated plan summary

Raw binary and JSON formats require `--sensitive-artifacts` because Terraform
plans can retain credentials and sensitive values.

The invocation syntax for existing inputs is unchanged. Provider credentials
remain Dagger `Secret` arguments supplied with `env:`, and callers still pass a
backend file with `--backend-config-file`. The module immediately converts that
file's contents to a secret mount; callers must not put the contents on the
command line or in a normal environment variable.

**Parameters:**

| Parameter | Required | Description |
|-----------|----------|-------------|
| `--kcl-source` | ✅ | Path to your KCL configuration directory |
| `--unifi-url` | ✅* | UniFi controller URL |
| `--unifi-api-key` | ✅* | UniFi API key |
| `--cloudflare-token` | ✅* | Cloudflare API token |
| `--cloudflare-account-id` | ✅* | Cloudflare account ID |
| `--zone-name` | ✅* | DNS zone name |
| `--unifi-only` | ❌ | Plan only UniFi DNS changes |
| `--cloudflare-only` | ❌ | Plan only Cloudflare Tunnel changes |
| `--state-dir` | ❌ | Path for persistent local state |
| `--backend-type` | ❌ | Backend type (s3, etc.) |
| `--backend-config-file` | ❌ | Backend configuration file |
| `--sensitive-artifacts` | ❌ | Include owner-only raw `.tfplan` and JSON artifacts plus a warning manifest |

*Required parameters depend on selective flags used.

**Selective Planning:**

| Flag | Effect | Required Parameters |
|------|--------|---------------------|
| (none) | Plan both UniFi and Cloudflare | All UniFi + Cloudflare params |
| `--unifi-only` | Plan only UniFi DNS | UniFi params only |
| `--cloudflare-only` | Plan only Cloudflare Tunnels | Cloudflare params only |

> **⚠️ Mutual Exclusion:** `--unifi-only` and `--cloudflare-only` cannot be used together.

**Examples:**

```bash
# Plan full deployment (UniFi + Cloudflare)
dagger call -m unifi-cloudflare-glue plan \
    --kcl-source=./kcl \
    --unifi-url=https://unifi.local:8443 \
    --unifi-api-key=env:UNIFI_API_KEY \
    --cloudflare-token=env:CF_TOKEN \
    --cloudflare-account-id=your-account-id \
    --zone-name=example.com \
    export --path=./plans

# Plan UniFi-only deployment
dagger call -m unifi-cloudflare-glue plan \
    --kcl-source=./kcl \
    --unifi-url=https://unifi.local:8443 \
    --unifi-api-key=env:UNIFI_API_KEY \
    --unifi-only \
    export --path=./plans

# Plan Cloudflare-only deployment
dagger call -m unifi-cloudflare-glue plan \
    --kcl-source=./kcl \
    --cloudflare-token=env:CF_TOKEN \
    --cloudflare-account-id=your-account-id \
    --zone-name=example.com \
    --cloudflare-only \
    export --path=./plans

# With persistent local state
dagger call -m unifi-cloudflare-glue plan \
    --kcl-source=./kcl \
    --unifi-url=https://unifi.local:8443 \
    --unifi-api-key=env:UNIFI_API_KEY \
    --cloudflare-token=env:CF_TOKEN \
    --cloudflare-account-id=your-account-id \
    --zone-name=example.com \
    --state-dir=./terraform-state \
    export --path=./plans

# With remote backend (S3)
dagger call -m unifi-cloudflare-glue plan \
    --kcl-source=./kcl \
    --unifi-url=https://unifi.local:8443 \
    --unifi-api-key=env:UNIFI_API_KEY \
    --cloudflare-token=env:CF_TOKEN \
    --cloudflare-account-id=your-account-id \
    --zone-name=example.com \
    --backend-type=s3 \
    --backend-config-file=./s3-backend.hcl \
    export --path=./plans
```

**Output Directory Structure:**

```
plans/
├── plan.txt               # Redacted human-readable plan
└── plan-summary.txt       # Aggregated summary
```

With `--sensitive-artifacts`, the directory additionally contains owner-only
`plan.tfplan`, `plan.json`, and `SENSITIVE-ARTIFACTS.md`. Treat the entire
directory as secret material, keep it encrypted, and securely delete it after use.

## Testing

### `test-integration`

Run integration tests with ephemeral resources against live APIs.

**Parameters:**

| Parameter | Required | Description |
|-----------|----------|-------------|
| `--source` | ✅ | Path to KCL configuration |
| `--cloudflare-zone` | ✅ | Test zone (e.g., `test.example.com`) |
| `--cloudflare-token` | ✅ | Cloudflare API token |
| `--cloudflare-account-id` | ✅ | Cloudflare account ID |
| `--unifi-url` | ✅ | UniFi controller URL |
| `--api-url` | ✅ | UniFi API URL |
| `--unifi-api-key` | ✅ | UniFi API key |
| `--test-mac-address` | ❌ | Real device MAC (default: "aa:bb:cc:dd:ee:ff") |
| `--cache-buster` | ❌ | Unique value to bypass cache (use `$(date +%s)`) |

**Examples:**

```bash
# Basic test
dagger call -m unifi-cloudflare-glue test-integration \
    --source=./kcl \
    --cloudflare-zone=test.example.com \
    --cloudflare-token=env:CF_TOKEN \
    --cloudflare-account-id=your-account-id \
    --unifi-url=https://unifi.local:8443 \
    --api-url=https://unifi.local:8443 \
    --unifi-api-key=env:UNIFI_API_KEY

# Force fresh execution
dagger call -m unifi-cloudflare-glue test-integration \
    --source=./kcl \
    --cloudflare-zone=test.example.com \
    --cloudflare-token=env:CF_TOKEN \
    --cloudflare-account-id=your-account-id \
    --unifi-url=https://unifi.local:8443 \
    --api-url=https://unifi.local:8443 \
    --unifi-api-key=env:UNIFI_API_KEY \
    --cache-buster=$(date +%s)

# With real MAC address
dagger call -m unifi-cloudflare-glue test-integration \
    --source=./kcl \
    --cloudflare-zone=test.example.com \
    --cloudflare-token=env:CF_TOKEN \
    --cloudflare-account-id=your-account-id \
    --unifi-url=https://unifi.local:8443 \
    --api-url=https://unifi.local:8443 \
    --unifi-api-key=env:UNIFI_API_KEY \
    --test-mac-address=de:ad:be:ef:12:34
```

### `hello`

Verify the module is working.

```bash
dagger call hello
```

## Module Calling Patterns

### 1. Installed Module Pattern (Recommended for Local Development)

After running `dagger install`, use the module name directly:

```bash
dagger call -m unifi-cloudflare-glue <function-name> \
    --kcl-source=./your-config \
    <other-parameters>
```

**Pros:**
- Shorter commands
- Persistent across terminal sessions
- Cleaner for iterative development

**Cons:**
- Requires initial `dagger install` step
- Version managed in `dagger.json`

### 2. Direct Remote Pattern (Recommended for CI/CD)

Call the module directly without installation:

```bash
dagger call -m github.com/SolomonHD/unifi-cloudflare-glue@v0.3.2 \
    unifi-cloudflare-glue <function-name> \
    --kcl-source=./your-config \
    <other-parameters>
```

**Pros:**
- No installation required
- Explicit version control in command
- Ideal for CI/CD pipelines

**Cons:**
- Longer commands
- Must repeat full URL each time

### Pattern Comparison

| Aspect | Installed Module | Direct Remote |
|--------|-----------------|---------------|
| **Command Length** | Short (`-m unifi-cloudflare-glue`) | Long (full URL + module name) |
| **Installation** | Required (`dagger install`) | Not required |
| **Versioning** | In `dagger.json` | In command (`@v0.3.2`) |
| **Best For** | Local development, iteration | CI/CD, one-off operations |

## CI/CD Integration

### Version Pinning Best Practices

**⚠️ ALWAYS use specific version tags (`@vX.Y.Z`) in production environments.**

**Benefits:**
- **Reproducibility**: Same version = same behavior
- **Predictability**: No unexpected breaking changes
- **Safety**: Test changes before upgrading

**Example GitHub Actions workflow:**

```yaml
name: Deploy Infrastructure

on:
  push:
    branches: [main]

jobs:
  deploy:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      
      - name: Install Dagger
        uses: dagger/dagger-for-github@v5
        with:
          install-only: true
      
      - name: Deploy with Dagger module
        run: |
          dagger call -m github.com/SolomonHD/unifi-cloudflare-glue@v0.3.2 \
            unifi-cloudflare-glue deploy \
            --kcl-source=./kcl \
            --unifi-url=${{ secrets.UNIFI_URL }} \
            --unifi-api-key=env:UNIFI_API_KEY \
            --cloudflare-token=env:CF_TOKEN \
            --cloudflare-account-id=${{ secrets.CF_ACCOUNT_ID }} \
            --zone-name=${{ secrets.CF_ZONE }}
        env:
          UNIFI_API_KEY: ${{ secrets.UNIFI_API_KEY }}
          CF_TOKEN: ${{ secrets.CF_TOKEN }}
```

**Key CI/CD patterns:**

- Use **direct remote pattern** (no installation step)
- **Pin versions** for reproducibility
- Store **secrets in CI environment variables**
- Use **ephemeral state** or remote backend

### Adapting to Other CI Systems

This pattern works with any CI system (GitLab CI, CircleCI, Jenkins, etc.):

1. Install Dagger CLI
2. Set environment variables for secrets
3. Call module using direct remote pattern
4. Use appropriate state management

See [Dagger CI integration docs](https://docs.dagger.io/integrations/ci) for platform-specific guidance.

## Additional Resources

- **KCL configuration examples**: See [`examples/homelab-media-stack/`](../examples/homelab-media-stack/)
- **Function signatures**: Run `dagger functions` to list all available functions
- **Parameter details**: Use `dagger call <function> --help`
- **KCL language guide**: [KCL Documentation](https://kcl-lang.io/)
