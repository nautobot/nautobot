from django.db import migrations, models


def populate_vpn_id_numeric(apps, schema_editor):
    """Fill vpn_id_numeric for existing VPNs, by the same rule as VPN.save().

    The rule is repeated here rather than imported, so this migration keeps working if VPN.save() changes later.
    """
    VPN = apps.get_model("vpn", "VPN")
    vpns_to_update = []
    for vpn in VPN.objects.only("pk", "vpn_id").iterator(chunk_size=2000):
        if vpn.vpn_id.isascii() and vpn.vpn_id.isdigit() and int(vpn.vpn_id) <= models.BigIntegerField.MAX_BIGINT:
            vpn.vpn_id_numeric = int(vpn.vpn_id)
            vpns_to_update.append(vpn)
    VPN.objects.bulk_update(vpns_to_update, ["vpn_id_numeric"], batch_size=2000)


class Migration(migrations.Migration):
    dependencies = [
        ("vpn", "0005_vpn_id_numeric"),
    ]

    operations = [
        # Reversing needs no data change: migrating back to 0005 keeps the column, and going further back drops it.
        migrations.RunPython(populate_vpn_id_numeric, migrations.RunPython.noop),
    ]
