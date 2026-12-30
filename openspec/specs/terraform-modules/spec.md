# terraform-modules Specification

## Purpose
TBD - created by archiving change project-scaffolding. Update Purpose after archive.
## Requirements
### Requirement: Terraform Module Structure

Each Terraform module SHALL follow a standard file structure with current provider declarations and documentation.

#### Scenario: unifi-dns module structure
- **GIVEN** the `terraform/modules/unifi-dns/` directory exists
- **WHEN** the community provider migration is complete
- **THEN** `versions.tf` MUST declare Terraform >= 1.5.0 and `ubiquiti-community/unifi` = 0.70.2-dns-registration.1
- **AND** `main.tf`, `variables.tf`, and `outputs.tf` MUST define the community client/DNS resources, inputs, and outputs
- **AND** `README.md` MUST document API-key and compatibility authentication plus migration behavior

#### Scenario: cloudflare-tunnel module structure
- **GIVEN** the `terraform/modules/cloudflare-tunnel/` directory exists
- **WHEN** the UniFi provider migration is complete
- **THEN** its `versions.tf`, `main.tf`, `variables.tf`, `outputs.tf`, and `README.md` MUST remain present and functionally unchanged with Terraform >= 1.5.0 and the reviewed `cloudflare/cloudflare` v5 declaration

### Requirement: Terraform Version Constraints

All Terraform modules SHALL declare current Terraform core and provider constraints appropriate to their implementation.

#### Scenario: unifi-dns versions.tf is valid
- **GIVEN** the `terraform/modules/unifi-dns/versions.tf` file exists
- **WHEN** validated with Terraform
- **THEN** it MUST declare `required_version = ">= 1.5.0"`
- **AND** it MUST declare `required_providers.unifi.source = "ubiquiti-community/unifi"` and `required_providers.unifi.version = "= 0.70.2-dns-registration.1"`

#### Scenario: glue versions.tf is valid
- **GIVEN** the `terraform/modules/glue/versions.tf` file exists
- **WHEN** validated with Terraform
- **THEN** its UniFi declaration MUST match the unifi-dns module
- **AND** its Cloudflare and random provider declarations MUST remain on their reviewed versions

#### Scenario: cloudflare-tunnel versions.tf is valid
- **GIVEN** the `terraform/modules/cloudflare-tunnel/versions.tf` file exists
- **WHEN** the UniFi provider migration is applied
- **THEN** it MUST continue to declare Terraform `>= 1.5.0`, `cloudflare/cloudflare` v5.x, and `hashicorp/random` v3.x on their reviewed constraints

### Requirement: Module Documentation

Each Terraform module SHALL have a README.md with standard sections.

#### Scenario: unifi-dns README exists
Given the `terraform/modules/unifi-dns/README.md` file exists
When the documentation is reviewed
Then it SHALL contain:
  - A heading with the module name
  - A brief description of the module's purpose
  - Placeholder sections for requirements, usage, inputs, and outputs

#### Scenario: cloudflare-tunnel README exists
Given the `terraform/modules/cloudflare-tunnel/README.md` file exists
When the documentation is reviewed
Then it SHALL contain:
  - A heading with the module name
  - A brief description of the module's purpose
  - Placeholder sections for requirements, usage, inputs, and outputs

### Requirement: Community client model preserves DNS IP derivation
The UniFi DNS module MUST manage one client per normalized configured MAC and derive A-record values from qualified `last_ip` without active-only regressions; production migration MUST guard existing-object/site identity before potentially mutating reads/imports.

#### Scenario: Existing remembered or active client is evaluated
- **WHEN** the community provider refreshes the client resource
- **THEN** the resource MUST set `dns_registration_only = true` and retain `allow_existing = true` and `skip_forget_on_destroy = true`
- **AND** its usable `last_ip` MUST feed the corresponding device A record

#### Scenario: Offline client has an unusable IP
- **WHEN** an offline client's `last_ip` is null, stale against qualified policy, or unexpectedly differs from intended legacy behavior
- **THEN** strict-mode diagnostics MUST identify the affected MAC without secrets
- **AND** production migration MUST stop before state removal or apply

### Requirement: Preserve controller-managed DHCP settings across the community provider migration

The UniFi DNS module MUST preserve the controller's current reservation mode, fixed address, and network assignment during client adoption, import, refresh, DNS-owned client metadata updates, and removal from Terraform management. Client operations MUST NOT clear and restore a reservation as an intermediate step or replay stale DHCP settings from a saved plan or prior state.

#### Scenario: A remembered client with a fixed reservation is adopted or imported

- **GIVEN** a remembered client with a fixed DHCP reservation in the intended controller and site
- **WHEN** its normalized MAC is first adopted for DNS or imported during the provider handoff
- **THEN** the same remote client and all parts of its reservation MUST be preserved
- **AND** DNS MUST continue to use the client's qualified IP without replacing the client or its records

#### Scenario: An operator changes a reservation after a metadata update is planned

- **GIVEN** a saved plan to change a DNS-owned client setting such as the display name
- **WHEN** an operator changes the DHCP reservation before the plan is applied
- **THEN** refresh and any permitted metadata write MUST preserve the latest controller settings
- **AND** the write MUST stop before modifying the client if preservation cannot be established
- **AND** once the desired metadata is applied safely, an unchanged replan MUST propose no client update or replacement

#### Scenario: Client identity or DHCP state is inconclusive

- **WHEN** lookup fails, matches multiple clients for the site and normalized MAC, or lacks information necessary to establish a safe write
- **THEN** the module MUST report the affected client and reason without exposing secrets
- **AND** no registration or update MUST be issued for that client

#### Scenario: An active dynamic client has no remembered entry

- **WHEN** first-time DNS onboarding confirms that an active dynamic client has no remembered entry at the intended site
- **THEN** registration MUST precede the current IP lookup and MUST NOT assign a fixed reservation
- **AND** the device A record MUST use the current primary address and follow subsequent DHCP lease changes
- **AND** equivalent supported MAC spellings MUST select the same client and DNS records without duplication or replacement

#### Scenario: A remembered client is removed from DNS management

- **WHEN** a caller removes the client's DNS registration from Terraform management
- **THEN** the controller MUST retain the same remembered client and its current DHCP settings

#### Scenario: The exact community release is qualified before handoff

- **WHEN** the isolated migration rehearsal and exact-provider fixtures exercise these client operations
- **THEN** authoritative controller observations and request evidence MUST demonstrate that reservation settings survived unchanged throughout Terraform operations, including the client metadata update
- **AND** qualification MUST confirm that inconclusive client state causes no client writes and that DNS follows the dynamic client's changed address
- **AND** missing or inconclusive evidence MUST block production handoff

### Requirement: Community DNS schema preserves record semantics
The module MUST map A/CNAME records using `record_type`, `value`, and qualified duration/null TTL semantics while preserving name, enabled state, site, and target.

#### Scenario: Existing DNS configuration is planned after import
- **WHEN** the community provider refreshes all imported DNS records
- **THEN** Terraform MUST propose no record recreation or value change solely because of schema translation

#### Scenario: Legacy TTL is zero or default
- **WHEN** the exact provider contract maps legacy zero/default to null or omission
- **THEN** configuration MUST preserve that semantic value rather than blindly emit `0s`
- **AND** explicit positive-duration and null/default round trips MUST produce zero drift
