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
