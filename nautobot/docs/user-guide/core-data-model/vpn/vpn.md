# VPN

A VPN object in Nautobot serves two complementary purposes:

1. **Tunnel-based VPNs** — A VPN can group multiple [VPN Tunnels](vpntunnel.md) that share similar characteristics (e.g. connections to AWS) or belong to the same organizational unit such as a WAN (e.g. DM-VPN).
2. **Overlay and service-style VPNs** — A VPN can represent an overlay or carrier service (e.g. VXLAN-EVPN, VPLS, E-Line) with [VPN Terminations](vpntermination.md) that bind the service to local attachment points such as VLANs, device interfaces, or VM interfaces.

When creating a VPN, users can specify a [VPN Profile](vpnprofile.md) that defines common settings and policies such as encryption methods, authentication protocols, and keepalive parameters.

!!! warning
    VPN Profiles assigned to VPNs are not automatically inherited by associated VPN Tunnels. At the moment, it remains the user's responsibility to decide how to use and consume this feature in their configuration templates. We consider introducing an inheritance mechanism in a later version that will make VPN Profiles even easier to use.

![VPN Detail View](../../../media/models/vpn_models_vpn_detail_light.png#only-light){ .on-glb }
![VPN Detail View](../../../media/models/vpn_models_vpn_detail_dark.png#only-dark){ .on-glb }
[//]: # ("`/vpn/vpns/<id>/`")

+++ 3.1.0
    The `service_type`, `status`, `extra_attributes` fields and support for [VPN Terminations](vpntermination.md) were added.

## Service Type

The optional `service_type` field classifies the VPN service. The following service types are available, grouped by category:

| Category | Service Type | Value |
|----------|-------------|-------|
| Tunnel | IPSec | `ipsec` |
| VPLS | VPWS | `vpws` |
| VPLS | VPLS | `vpls` |
| VXLAN | VXLAN | `vxlan` |
| VXLAN | VXLAN-EVPN | `vxlan-evpn` |
| EVPN | MPLS EVPN | `mpls-evpn` |
| EVPN | PBB EVPN | `pbb-evpn` |
| EVPN | EVPN VPWS | `evpn-vpws` |
| E-Line | EPL | `epl` |
| E-Line | EVPL | `evpl` |
| E-LAN | Ethernet Private LAN | `ep-lan` |
| E-LAN | Ethernet Virtual Private LAN | `evp-lan` |
| E-Tree | Ethernet Private Tree | `ep-tree` |
| E-Tree | Ethernet Virtual Private Tree | `evp-tree` |
| Other | SPB | `spb` |

The service type influences validation behavior — see [Validation Rules](#validation-rules) below.

## Extra Attributes

The `extra_attributes` field is a free-form JSON field for storing scalar service metadata that does not map to a dedicated Nautobot object. For example, it can hold provider-specific identifiers, contract references, or service parameters. It should not be used to store references to real Nautobot objects — use foreign key relationships for that purpose.

## Numeric Identifier

+++ 3.4.0
    The `vpn_id_numeric` field was added.

When the VPN identifier (`vpn_id`) is written with the digits 0-9 only, such as the VNI `10100`, Nautobot also stores it as a number in the read-only `vpn_id_numeric` field. Other identifiers, such as `65000:100`, leave it empty.

This lets you filter VPNs by a numeric range in the REST API and GraphQL, for example `/api/vpn/vpns/?vpn_id_numeric__gte=10000&vpn_id_numeric__lte=19999`. It also makes the Identifier column of the VPN list sort numbers by value (`9` before `10`), followed by any non-numeric identifiers.

## VPN Group

+++ 3.4.0
    The `vpn_group` field was added.

A VPN can optionally belong to a [VPN group](vpngroup.md), which is a pool of identifiers such as VXLAN VNIs. The VPN must then use an identifier from the group's range that no other VPN in the group uses; see [Validation Rules](#validation-rules).

## Validation Rules

The following validation rules apply to VPNs:

- VXLAN-based service types (`vxlan`, `vxlan-evpn`) require the VPN identifier to be a numeric VNI (VXLAN Network Identifier) in the range 1 to 16,777,214, written with the digits 0-9 only (for example `100`, not `+100` or `1_000`).
- A VPN in a [VPN group](vpngroup.md) must have an identifier written with the digits 0-9 and no leading zeros, inside the group's range and not used by another VPN in the group. If the group has a service type, the VPN must have the same service type.
- Point-to-point service types (`vpws`, `evpn-vpws`, `epl`, `evpl`) limit [VPN Terminations](vpntermination.md) to a maximum of two per VPN.
