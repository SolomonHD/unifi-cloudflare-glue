# terraform-modules Specification

## Purpose
TBD - created by archiving change project-scaffolding. Update Purpose after archive.
## Requirements
### Requirement: Terraform Module Structure

Each Terraform module SHALL follow a standard file structure with proper versioning and documentation.

#### Scenario: unifi-dns module structure
Given the `terraform/modules/unifi-dns/` directory exists
When the module scaffolding is complete
Then the following files SHALL exist:
  - `versions.tf` declaring Terraform >= 1.5.0 and unifi provider ~> 0.41
  - `main.tf` for resource definitions (may be empty initially)
  - `variables.tf` for input variables (may be empty initially)
  - `outputs.tf` for output values (may be empty initially)
  - `README.md` documenting module purpose and usage

#### Scenario: cloudflare-tunnel module structure
Given the `terraform/modules/cloudflare-tunnel/` directory exists
When the module scaffolding is complete
Then the following files SHALL exist:
  - `versions.tf` declaring Terraform >= 1.5.0 and cloudflare provider ~> 4.0
  - `main.tf` for resource definitions (may be empty initially)
  - `variables.tf` for input variables (may be empty initially)
  - `outputs.tf` for output values (may be empty initially)
  - `README.md` documenting module purpose and usage

### Requirement: Terraform Version Constraints

All Terraform modules SHALL declare appropriate version constraints for Terraform core and providers.

#### Scenario: unifi-dns versions.tf is valid
Given the `terraform/modules/unifi-dns/versions.tf` file exists
When validated with Terraform
Then it SHALL declare:
  - `required_version` of `>= 1.5.0`
  - `required_providers` containing `unifi` with `source = "paultyng/unifi"` and `version = "~> 0.41"`

#### Scenario: cloudflare-tunnel versions.tf is valid
Given the `terraform/modules/cloudflare-tunnel/versions.tf` file exists
When validated with Terraform
Then it SHALL declare:
  - `required_version` of `>= 1.5.0`
  - `required_providers` containing `cloudflare` with `source = "cloudflare/cloudflare"` and `version = "~> 4.0"`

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

### Requirement: Preserve controller-managed DHCP settings

The DNS module SHALL leave the controller's current reservation status, fixed address and network selection intact throughout the client lifecycle. It SHALL never clear and restore those settings as an intermediate step.

#### Scenario: First adoption of a remembered client

- **WHEN** a caller first registers a MAC that already has a fixed lease on a specific network
- **THEN** the requested DNS registration succeeds without disturbing any part of the reservation
- **AND** an independent controller read confirms the original enabled status, fixed address and network identity

#### Scenario: Refresh and update after an operator changes the reservation

- **WHEN** an operator changes a managed client's reservation and the caller refreshes and updates its display name
- **THEN** the latest controller settings survive both operations
- **AND** a subsequent unchanged plan proposes no client updates or replacements

#### Scenario: Stop managing DNS for a remembered client

- **WHEN** the caller removes the registration from DNS management
- **THEN** the controller retains the remembered client and its DHCP settings

### Requirement: Refuse unsafe client adoption or updates

The DNS module SHALL stop before mutating an affected client when the client identity is ambiguous or the operation cannot reliably preserve controller-managed settings.

#### Scenario: Inconclusive client state

- **WHEN** a lookup fails, matches multiple clients for the site and normalized MAC, or returns incomplete reservation information needed for a safe update
- **THEN** the operation reports the affected client and reason without exposing secrets
- **AND** no registration or update is issued for that client

### Requirement: Retain dynamic client discovery

The module SHALL register an unremembered dynamic client before looking up its current address, without assigning a fixed lease. Equivalent MAC spellings SHALL retain the same client identity and record mapping.

#### Scenario: Active client without a remembered entry

- **WHEN** a caller declares an active dynamic client that requires registration to be discoverable
- **THEN** registration precedes address lookup and the resulting private DNS record uses the current primary address
- **AND** the client remains dynamic and subsequent lookups can follow lease changes

#### Scenario: Equivalent MAC notation on a repeat run

- **WHEN** only the supported spelling of a client's MAC changes
- **THEN** the same client and DNS records are selected without duplication or replacement
