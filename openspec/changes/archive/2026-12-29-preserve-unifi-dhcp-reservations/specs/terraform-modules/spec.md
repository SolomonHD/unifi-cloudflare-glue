# UniFi DNS client registration

## ADDED Requirements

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
