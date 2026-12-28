# VLANS and VLAN Groups

Each VLAN may be assigned to a location, tenant, and/or VLAN group.

Each VLAN must be assigned a status. The following statuses are available by default:

* Active
* Reserved
* Deprecated

In general, VLANs can have overlapping names and IDs. The exception to this is VLANs within a VLAN Group: each VLAN within a group must have a unique ID and name.  
A VLAN Group may be assigned to a specific location, but a Group cannot belong to multiple locations. VLANs may be assigned to a specific location as well.

The Nautobot documentation has more info about [VLANs](../../core-data-model/ipam/vlan.md) and [VLAN Groups](../../core-data-model/ipam/vlangroup.md).

## VLAN Example

The following example will show:

* Creating a `vlan 200` without a location assignment (_global_ scope)
* Creating two VLANs, each with overlapping Names and IDs: ID = `100` and Name = `vlan 100`
    * Neither of the `vlan 100` instances will be assigned to a group, but each of the VLANs will be assigned to a different location (_location-specific_ scope)
* How the _location-specific_ and _global_ scopes affect which VLANs can be assigned on which Devices

!!! note
    This example will require a Location (`Ottawa 1`) within a Parent Location (`Ottawa`) in the `North America` Parent Location in addition to the `Vancouver 1` Location and `Vancouver` Parent Location created prior.
    Refer back to the [Create a Location](creating-devices.md#creating-a-location) sections to do so.

### Creating the VLANs

1. Click on **IPAM** in the left sidebar menu
2. Under the **VLANS** section, select **VLANS**.
    * From this page, you can view existing VLANs.
    * Click the `+ Add VLAN` button.
3. Populate `ID` with `200`
4. Populate `Name` with `vlan 200`
5. Select `Status` as `Active`
6. Click on `Create and Add Another` to save; you will then be taken to the `Add a new VLAN` form

!!! note
    The required parameters to create a new VLAN are bolded in the `Add a new VLAN` form: **ID**, **Name**, and **Status**

![Create VLANs 1](../images/getting-started-nautobot-ui/22-create-vlans-light.webp#only-light){ .on-glb }
![Create VLANs 1](../images/getting-started-nautobot-ui/22-create-vlans-dark.webp#only-dark){ .on-glb }

Now we'll create two instances of VLANs, each with **ID** = `100` and **Name** = `vlan 100` and an `Active` **Status**.
The differentiator will be that one instance will be assigned to the `Vancouver 1` Site and the other to the `Ottawa 1` Site.

On the `Add a new VLAN` form:

1. Populate `ID` with `100`
2. Populate `Name` with `vlan 100`
3. Select `Status` as `Active`
4. Select `ANG01` from the `Location` selector drop-down
5. Click on the `Create and Add Another` button

On the `Add a new VLAN` form:

1. Populate `ID` with `100`
2. Populate `Name` with `vlan 100`
3. Select `Status` as `Active`
4. Select `BRE01` from the `Location` selector drop-down
5. Click on the `Create` button when complete with the second instance

![Create VLANs 2](../images/getting-started-nautobot-ui/23-create-vlans-2-light.webp#only-light){ .on-glb }
![Create VLANs 2](../images/getting-started-nautobot-ui/23-create-vlans-2-dark.webp#only-dark){ .on-glb }

Once you've created the three VLANs and then hit the `Create` button, you will be taken to the **VLANs** main page. On that page,
you'll see the three VLANs and the Location assignment for each one. Each `vlan 100` instance will have a Location assignment, while
`vlan 200` will not:

![VLAN main page](../images/getting-started-nautobot-ui/24-vlan-main-page-light.webp#only-light){ .on-glb }
![VLAN main page](../images/getting-started-nautobot-ui/24-vlan-main-page-dark.webp#only-dark){ .on-glb }

### Assigning VLANs to an Interface

To assign a VLAN to an Interface:

1. Click on the **Devices** in the left sidebar menu
2. Under the **Devices** section, select **Devices** to view existing devices.
3. Click on the Devices you wish to add a VLAN to (`ang01-edge-01`) in this example
4. Click on the `Edit` button for the `xe-0/0/0` Interface to go to the `Editing interface xe-0/0/0` page
    * On the `Editing interface xe-0/0/0` page, set `802.1Q` Mode to `Access` (or whatever mode you need) and then click on the VLAN drop-down selector. Notice that there are two choices:
        * One choice is the `vlan 100` instance specifically assigned to the `ANG01` Location
        * The other choice is `vlan 200`, which was not assigned to a Location, and thus has a global scope

![Add VLAN to interface 1](../images/getting-started-nautobot-ui/25-add-vlan-to-interface-light.webp#only-light){ .on-glb }
![Add VLAN to interface 1](../images/getting-started-nautobot-ui/25-add-vlan-to-interface-dark.webp#only-dark){ .on-glb }

!!! note
    The `vlan 100` instance that is assigned to the `BRE01` Location does not show up as an option for the `ANG01` Location

![Add VLAN to interface 2](../images/getting-started-nautobot-ui/26-add-vlan-to-interface-2-light.webp#only-light){ .on-glb }
![Add VLAN to interface 2](../images/getting-started-nautobot-ui/26-add-vlan-to-interface-2-dark.webp#only-dark){ .on-glb }
