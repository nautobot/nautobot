from nautobot.core.models.querysets import RestrictedQuerySet


def with_vpn_id_numeric(field_names):
    """Return `field_names` as a list, with `vpn_id_numeric` added if `vpn_id` is among them, to save both together."""
    field_names = list(field_names)
    if "vpn_id" in field_names and "vpn_id_numeric" not in field_names:
        field_names.append("vpn_id_numeric")
    return field_names


class VPNQuerySet(RestrictedQuerySet):
    """
    QuerySet for VPN objects.

    `bulk_create()` and `bulk_update()` don't call `VPN.save()`, so they derive `vpn_id_numeric` here in the same way,
    as the database relies on it to keep identifiers unique within a VPN group. `update()` and raw SQL still don't.
    """

    def bulk_create(self, objs, *args, **kwargs):
        objs = list(objs)
        for vpn in objs:
            vpn.vpn_id_numeric = vpn._get_vpn_id_numeric()
        if kwargs.get("update_fields"):
            # Rows that conflict are updated instead, with only these fields.
            kwargs["update_fields"] = with_vpn_id_numeric(kwargs["update_fields"])
        return super().bulk_create(objs, *args, **kwargs)

    def bulk_update(self, objs, fields, *args, **kwargs):
        objs = list(objs)
        fields = with_vpn_id_numeric(fields)
        if "vpn_id" in fields:
            for vpn in objs:
                vpn.vpn_id_numeric = vpn._get_vpn_id_numeric()
        return super().bulk_update(objs, fields, *args, **kwargs)
