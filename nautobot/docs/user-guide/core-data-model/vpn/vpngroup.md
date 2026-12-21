# VPN Groups

+++ 3.4.0

A VPN group is a pool of VPN identifiers, such as VXLAN Network Identifiers (VNIs), from which VPNs get their identifier. It does for VPN identifiers what a [VLAN group](../ipam/vlangroup.md) does for VLAN IDs.

Each VPN group may optionally be assigned to a location, whose location type must permit VPN groups, and to a tenant. It may also record the [service type](vpn.md#service-type) of the VPNs it is meant for, for example VXLAN-EVPN.

## VPN Group Ranges

Every VPN group has a mandatory `range` field, which lists the identifiers the group permits. Unlike VLAN groups, there is no default: no single range suits every network, so you choose it when you create the group. The range accepts commas and dashes, for example:

* `10000`
* `10000-19999`
* `10000-19999,30000-30999`

Every value must be between 1 and 16,777,214, the range of valid VXLAN VNIs. Large ranges are fine: a range is stored and checked as a list of `(start, end)` intervals, and is never expanded into individual identifiers.

## VPNs in a VPN Group

A [VPN](vpn.md) joins a group through its optional `vpn_group` field. While a VPN is in a group:

* its identifier (`vpn_id`) must be a number written with the digits 0-9 and no leading zeros, for example `10100` (not `010100`),
* the identifier must be inside the group's range,
* no other VPN in the group may have the same identifier, and
* if the group has a service type, the VPN must have the same service type.

The same identifier may still be used in other VPN groups, and by VPNs that are not in any group.

A group's range can't be changed to leave out an identifier that one of its VPNs uses, and its service type can't be changed while it has VPNs of another service type. A VPN group can't be deleted while it still has VPNs.

## Available Identifiers

A VPN group's page lists its VPNs in identifier order, with a row for each block of identifiers that are still free, for example "8 IDs available (10002-10009)". Each of these rows opens the form for a new VPN with the group, the first identifier of the block and the group's service type already filled in. The **Add a VPN** button does the same with the group's lowest free identifier. This is a suggestion, not a reservation: if another VPN takes the identifier first, saving the form reports it as a duplicate.

Free identifiers are worked out from the identifiers in use, without expanding the range, so large ranges such as `1-16777214` are handled efficiently. Identifiers used by VPNs that you don't have permission to view are not shown as free.
