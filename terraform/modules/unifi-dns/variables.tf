# Input variables for UniFi DNS module
# These will be populated from KCL-generated configuration

variable "config" {
  description = "Configuration object containing devices, domain settings, and controller configuration. Either config or config_file must be provided."
  type        = any
  default     = null
}

variable "config_file" {
  description = "Path to a JSON file containing the UniFi DNS configuration. Either config or config_file must be provided."
  type        = string
  default     = ""
}

variable "strict_mode" {
  description = "Require a usable last_ip for every configured NIC. A primary A record always requires a usable IPv4 address."
  type        = bool
  default     = false
}

variable "dns_ttl_seconds" {
  description = "Optional per-record DNS TTLs in seconds by FQDN. Omit an entry or use zero for the controller default."
  type        = map(number)
  default     = {}
  nullable    = false

  validation {
    condition = alltrue([
      for seconds in values(var.dns_ttl_seconds) :
      seconds == null ? true : seconds >= 0 && seconds <= 65535 && floor(seconds) == seconds
    ])
    error_message = "DNS TTLs must be whole seconds from 0 through 65535."
  }
}

# ==============================================================================
# UniFi Provider Configuration
# ==============================================================================

variable "unifi_url" {
  description = "URL of the UniFi controller (e.g., https://unifi.local:8443)"
  type        = string
}

variable "api_url" {
  description = "URL of the UniFi API (defaults to unifi_url)"
  type        = string
  default     = ""
}

variable "unifi_insecure" {
  description = "Skip TLS certificate verification for UniFi controller (useful for self-signed certificates)"
  type        = bool
  default     = false
}
