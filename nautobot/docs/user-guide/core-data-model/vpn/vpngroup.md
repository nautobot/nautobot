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

## Allocating Identifiers with the REST API

VPN groups have a REST API endpoint that lists their free identifiers and creates VPNs that use them:

`/api/vpn/vpn-groups/<vpn_group_id>/available-vpn-ids/`

Listing free identifiers needs permission to view VPN groups and VPNs. Creating VPNs also needs permission to add VPNs.

### Listing Available Identifiers

A `GET` request returns the group's lowest free identifiers, in ascending order. In this example, the group's range is `10000-10999` and a VPN already uses `10001`:

```no-highlight
curl -X GET -H "Authorization: Token $TOKEN" \
-H "Accept: application/json; version=3.4; indent=4" \
"http://nautobot/api/vpn/vpn-groups/4f031f2f-9c54-4b9e-9a6f-1ac0fd7289d9/available-vpn-ids/?limit=3"
```

```json
{
    "count": 3,
    "next": null,
    "previous": null,
    "results": [
        10000,
        10002,
        10003
    ]
}
```

The `limit` parameter works as it does on other endpoints: without it, `PAGINATE_COUNT` identifiers are returned, it can't be more than `MAX_PAGE_SIZE`, and `limit=0` returns that maximum. As a range can hold millions of free identifiers, the maximum is 1,000 even when `MAX_PAGE_SIZE` is disabled. The results are not paginated. As on the group's page, identifiers used by VPNs that you don't have permission to view are not listed as free.

### Creating VPNs with Available Identifiers

A `POST` request to the same endpoint creates VPNs in the group, much like a `POST` request to `/api/vpn/vpns/`, with these differences:

* It accepts a single VPN or a list of VPNs, and always returns a list.
* A VPN without a `vpn_id` gets the lowest free identifier. A VPN may still give its own `vpn_id`, and the free identifiers are then assigned around it.
* The VPN group is the one in the URL, so `vpn_group` can be left out. If it is given, it must be the same group.
* If the group has a service type, it is used for each VPN that doesn't give one.
* Either every VPN in the request is created, or none is:
    * a `vpn_id` or `name` given more than once returns `400 Bad Request`,
    * a `vpn_id` already used by a VPN in the group returns `409 Conflict`,
    * too few free identifiers for the VPNs without a `vpn_id` returns `409 Conflict`,
    * a conflicting change saved by another request at the same time returns `409 Conflict`, and the request can be retried, and
    * each VPN is validated as usual, so for example a `vpn_id` outside the group's range returns `400 Bad Request`.

Requests to this endpoint for the same VPN group are handled one at a time, so requests made in parallel never get the same identifier.

The following request creates two VPNs. The first gets the lowest free identifier, `10000`, and the second asks for `10010`:

```no-highlight
curl -X POST -H "Authorization: Token $TOKEN" \
-H "Content-Type: application/json" \
-H "Accept: application/json; version=3.4; indent=4" \
http://nautobot/api/vpn/vpn-groups/4f031f2f-9c54-4b9e-9a6f-1ac0fd7289d9/available-vpn-ids/ \
--data '[
{"name": "Tenant A L2VNI"},
{"name": "Tenant B L2VNI", "vpn_id": "10010"}
]'
```

```json
{
    "count": 2,
    "next": null,
    "previous": null,
    "results": [
        {
            "id": "9669f29b-c9ad-4bdc-bca0-f82fd9622fa2",
            "object_type": "vpn.vpn",
            "display": "Tenant A L2VNI",
            "url": "http://nautobot/api/vpn/vpns/9669f29b-c9ad-4bdc-bca0-f82fd9622fa2/",
            "natural_slug": "tenant-a-l2vni_9669",
            "name": "Tenant A L2VNI",
            "description": "",
            "vpn_id": "10000",
            "vpn_id_numeric": 10000,
            "service_type": "vxlan-evpn",
            "extra_attributes": {},
            "vpn_group": {
                "id": "4f031f2f-9c54-4b9e-9a6f-1ac0fd7289d9",
                "object_type": "vpn.vpngroup",
                "url": "http://nautobot/api/vpn/vpn-groups/4f031f2f-9c54-4b9e-9a6f-1ac0fd7289d9/"
            },
            "vpn_profile": null,
            "role": null,
            "tenant": null,
            "status": null,
            "created": "2026-12-21T11:15:31.220894Z",
            "last_updated": "2026-12-21T11:15:31.220901Z",
            "notes_url": "http://nautobot/api/vpn/vpns/9669f29b-c9ad-4bdc-bca0-f82fd9622fa2/notes/",
            "custom_fields": {},
            "computed_fields": {},
            "relationships": {},
            "tags": []
        },
        {
            "id": "ed276289-ce7e-4959-a389-4e244bd6139d",
            "object_type": "vpn.vpn",
            "display": "Tenant B L2VNI",
            "url": "http://nautobot/api/vpn/vpns/ed276289-ce7e-4959-a389-4e244bd6139d/",
            "natural_slug": "tenant-b-l2vni_ed27",
            "name": "Tenant B L2VNI",
            "description": "",
            "vpn_id": "10010",
            "vpn_id_numeric": 10010,
            "service_type": "vxlan-evpn",
            "extra_attributes": {},
            "vpn_group": {
                "id": "4f031f2f-9c54-4b9e-9a6f-1ac0fd7289d9",
                "object_type": "vpn.vpngroup",
                "url": "http://nautobot/api/vpn/vpn-groups/4f031f2f-9c54-4b9e-9a6f-1ac0fd7289d9/"
            },
            "vpn_profile": null,
            "role": null,
            "tenant": null,
            "status": null,
            "created": "2026-12-21T11:15:31.236249Z",
            "last_updated": "2026-12-21T11:15:31.236255Z",
            "notes_url": "http://nautobot/api/vpn/vpns/ed276289-ce7e-4959-a389-4e244bd6139d/notes/",
            "custom_fields": {},
            "computed_fields": {},
            "relationships": {},
            "tags": []
        }
    ]
}
```
