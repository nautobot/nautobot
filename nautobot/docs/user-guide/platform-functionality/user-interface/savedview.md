# Saved Views

+++ 2.3.0

Saved Views give users the ability to save multiple configurations of list views, including table columns, filtering, pagination, and sorting, for ease of later use and reuse.

The essential attributes for a Saved View are `owner`, `name`, `view`, `is_shared` and `is_global_default`. The `owner` attribute links to the user account that created the Saved View. The `view` attribute refers to the specific list view from which the Saved View is derived, such as `dcim:device_list` or `circuits:circuit_list`.
The `is_shared` attribute dictates whether a Saved View will be made available for other users to select. The `is_global_default` attribute (which may be set on a single Saved View per list view) makes this Saved View the default for all users of the system unless they specifically set their own default view (more on this below).

When a user creates a new Saved View, the `owner` and `view` attributes are automatically populated. The user only needs to provide the `name` attribute, which, in combination with owner and view, must form a unique set and set the `is_shared` attribute.

The `config` attribute holds the configuration of the list view, stored as a `dictionary`. For example, a configuration for the list view `dcim:location_list` might appear as follows:

```json
{
    "filter_params": {
        "location_type": [
            "Campus",
            "Floor",
            "Building"
        ],
        "status": [
            "Active"
        ]
    },
    "pagination_count": 50,
    "sort_order": [
        "name"
    ],
    "table_config": {
        "LocationTable": {
            "columns": [
                "name",
                "status",
                "location_type",
                "parent",
                "tenant",
                "description",
                "facility",
                "asn",
                "tags"
            ]
        }
    }
}
```

Below is a user guide on how to create, update, save and use Saved Views in Nautobot.

## When to use Saved Views

This feature gives users the ability to save multiple list view configurations (table columns, filtering, pagination and sorting) into Saved View instances for ease of access during later use and reuse.

## How to use Saved Views

### How to create a new Saved View

Navigate to any saved-view-supported model's list view. (We will use Location List View for the purpose of this guide)

Note that there is a "Saved Views" icon on the right hand side.

![Location List View](../../feature-guides/images/saved-views/default-location-list-view_light.webp#only-light){ .on-glb }
![Location List View](../../feature-guides/images/saved-views/default-location-list-view_dark.webp#only-dark){ .on-glb }
[//]: # "`https://next.demo.nautobot.com/dcim/locations/`"

Configure the list view to your liking by clicking on the "Filter" and/or "Configure" buttons on the right hand side. You can also change the pagination from the dropdown on the bottom right side of the table and sort by a sortable column by clicking on the column header.

![Filter Button](../../feature-guides/images/saved-views/filter-button_light.webp#only-light){ .on-glb }
![Filter Button](../../feature-guides/images/saved-views/filter-button_dark.webp#only-dark){ .on-glb }
[//]: # "`https://next.demo.nautobot.com/dcim/locations/`"

![Applying Filters to Location List View](../../feature-guides/images/saved-views/filter-application-to-locations_light.webp#only-light){ .on-glb }
![Applying Filters to Location List View](../../feature-guides/images/saved-views/filter-application-to-locations_dark.webp#only-dark){ .on-glb }
[//]: # "`https://next.demo.nautobot.com/dcim/locations/`"

![Configure Button](../../feature-guides/images/saved-views/config-table-columns-to-locations_light.webp#only-light){ .on-glb }
![Configure Button](../../feature-guides/images/saved-views/config-table-columns-to-locations_dark.webp#only-dark){ .on-glb }
[//]: # "`https://next.demo.nautobot.com/dcim/locations/`"

Once you are satisfied with the current list view configurations, click on the "Saved Views" icon. There will be a "Actions" named "Save As New".

![Save As New View](../../feature-guides/images/saved-views/save-as-new-view-drop-down_light.webp#only-light){ .on-glb }
![Save As New View](../../feature-guides/images/saved-views/save-as-new-view-drop-down_dark.webp#only-dark){ .on-glb }
[//]: # "`https://next.demo.nautobot.com/dcim/locations/`"

Click the "Save As New" option, a modal should appear to prompt you to give a name to your new Saved View and decide whether to make this Saved View available to other users.

In this example, we will name this new Saved View "Branch Active Location List View" and make this view public (shared with other users).

![Saved View Modal](../../feature-guides/images/saved-views/save-view-modal_light.webp#only-light){ .on-glb }
![Saved View Modal](../../feature-guides/images/saved-views/save-view-modal_dark.webp#only-dark){ .on-glb }
[//]: # "`https://next.demo.nautobot.com/dcim/locations/`"

Click the "Save" button on the modal and the browser should take you to the new Saved View. Note the success banner on top of the page stating "Successfully created new Saved View Branch Active Location List View". Note that the current Saved View name also appeared in the page heading. This is an indicator that you are currently viewing a Saved View.

![Successfully Created New Saved View](../../feature-guides/images/saved-views/create-saved-view-success_light.webp#only-light){ .on-glb }
![Successfully Created New Saved View](../../feature-guides/images/saved-views/create-saved-view-success_dark.webp#only-dark){ .on-glb }

Click the "Saved Views" icon again and you should see your new Saved View's name and a new option "Update Current View" can be seen.

![Creating New Saved View](../../feature-guides/images/saved-views/dropdown-button-after-new-saved-view_light.webp#only-light){ .on-glb }
![Creating New Saved View](../../feature-guides/images/saved-views/dropdown-button-after-new-saved-view_dark.webp#only-dark){ .on-glb }

### How to update an existing Saved View

Stay on the same page where we just created the new Saved View and make some modifications to the view.

Note that the title font of the Saved View became italicized. This is an indicator that this Saved View currently has unsaved changes.

![Unsaved Saved View Add Filter](../../feature-guides/images/saved-views/unsaved-saved-view-1_light.webp#only-light){ .on-glb }
![Unsaved Saved View Add Filter](../../feature-guides/images/saved-views/unsaved-saved-view-1_dark.webp#only-dark){ .on-glb }

![Unsaved Saved View](../../feature-guides/images/saved-views/unsaved-saved-view-2_light.webp#only-light){ .on-glb }
![Unsaved Saved View](../../feature-guides/images/saved-views/unsaved-saved-view-2_dark.webp#only-dark){ .on-glb }

Click the "Saved Views" icon and you should now see the option "Update Current Saved View".

Click "Update Current Saved View" option and the page should refresh and you should see the success banner on top of the page stating "Successfully updated current view Branch Active Location List View".

Congratulations, you have successfully updated your Saved View!

![Updated Saved View](../../feature-guides/images/saved-views/updated-saved-view_light.webp#only-light){ .on-glb }
![Updated Saved View](../../feature-guides/images/saved-views/updated-saved-view_dark.webp#only-dark){ .on-glb }

### How to navigate Saved Views

There are several ways you can navigate Saved Views. As we've already seen, any given model list view has a "Saved Views" icon, which opens a drawer showing all Saved Views that you have access to for this view (those that you have created, and those that other users have created and shared). The Saved View that you're currently using will be highlighted.

Additionally, if you have the `extras:view_savedview` object permission (or are a superuser), you can view a table of all Saved Views created by any user for any list view, accessible from the navigation menu under "Extensibility -> Saved Views":

![Navigation Menu](../../feature-guides/images/saved-views/navigation-menu_light.webp#only-light){: style="width: 50%" .on-glb }
![Navigation Menu](../../feature-guides/images/saved-views/navigation-menu_dark.webp#only-dark){: style="width: 50%" .on-glb }

### How to set a Saved View as global default for all users

Setting or clearing the global default for an object list view requires the `extras:change_savedview` object permission, as it changes behavior for every user; the `extras:view_savedview` permission is what grants access to the Saved Views list page and its edit buttons. There can only be one global default for each object list view.

![Saved View Table Edit Button](../../feature-guides/images/saved-views/saved-view-admin-edit-buttons_light.webp#only-light){ .on-glb }
![Saved View Table Edit Button](../../feature-guides/images/saved-views/saved-view-admin-edit-buttons_dark.webp#only-dark){ .on-glb }

Clicking on the edit button will direct you to a standard edit view where you can edit the `name`, `is_shared` and `is_global_default` attributes of the current Saved View.

![Saved View Edit View](../../feature-guides/images/saved-views/saved-view-admin-edit-view_light.webp#only-light){ .on-glb }
![Saved View Edit View](../../feature-guides/images/saved-views/saved-view-admin-edit-view_dark.webp#only-dark){ .on-glb }

Check the box for `is_global_default` and click on the Update button.

You should be redirected to the Saved View list view with a success message. Now all users without a default view of their own will be directed to the selected Saved View when they access the given list view.

![Saved View Edit Success](../../feature-guides/images/saved-views/saved-view-admin-edit-success_light.webp#only-light){ .on-glb }
![Saved View Edit Success](../../feature-guides/images/saved-views/saved-view-admin-edit-success_dark.webp#only-dark){ .on-glb }

### How to hide a Saved View from all other users but yourself

In order to create a Saved View only for yourself to see, you should make sure that you uncheck the box for `is_shared` when you are creating a new Saved View. This keeps the Saved View out of every other user's Saved Views drawer, so you are the only one who can select it. Note that users with the `extras:view_savedview` object permission (and superusers) can still see it on the Saved Views list page, as described in [How to navigate Saved Views](#how-to-navigate-saved-views).

![Saved View Modal Unchecked](../../feature-guides/images/saved-views/saved-view-modal-unchecked_light.webp#only-light){ .on-glb }
![Saved View Modal Unchecked](../../feature-guides/images/saved-views/saved-view-modal-unchecked_dark.webp#only-dark){ .on-glb }

As an admin or a user with the appropriate permissions, you can also edit the `is_shared` attribute from Saved View Edit View. Make sure to uncheck both the `is_shared` box and the `is_global_default` box as a global default view will be automatically made as public to all users.

![Saved View Edit View Unchecked](../../feature-guides/images/saved-views/saved-view-admin-edit-view-unchecked_light.webp#only-light){ .on-glb }
![Saved View Edit View Unchecked](../../feature-guides/images/saved-views/saved-view-admin-edit-view-unchecked_dark.webp#only-dark){ .on-glb }

After the Saved View is updated, we can log in as a **different** user and see that this Saved View is not available in the Saved View dropdown of the ObjectListView.

### How to set a user-specific default Saved View

You can also set a Saved View as default for an object list view for yourself, overriding the global default. You can set a view as default by navigate to the view from the Saved View icon, for example, "Private Location List View". Clicking on the Saved Views icon again, you should be able to see the option named "Set As My Default".

![Set As My Default Button](../../feature-guides/images/saved-views/set-as-my-default-button_light.webp#only-light){ .on-glb }
![Set As My Default Button](../../feature-guides/images/saved-views/set-as-my-default-button_dark.webp#only-dark){ .on-glb }

Clicking on that option will set the current Saved View as your default view for this object list view. The page should refresh with a success message. Now whenever you access the Location list view, this Saved View will automatically be applied to it.

![Set As My Default Success](../../feature-guides/images/saved-views/set-as-my-default-success_light.webp#only-light){ .on-glb }
![Set As My Default Success](../../feature-guides/images/saved-views/set-as-my-default-success_dark.webp#only-dark){ .on-glb }

### How to clear configurations on a Saved View

Clicking the "No saved view" will direct you back to the default object list view with no Saved View applied.

![Clear View Button](../../feature-guides/images/saved-views/clear-view-button_light.webp#only-light){ .on-glb }
![Clear View Button](../../feature-guides/images/saved-views/clear-view-button_dark.webp#only-dark){ .on-glb }

## Saved Views and the REST API

Saved Views can also be managed through the `/api/extras/saved-views/` REST API endpoint, subject to the standard `extras.view_savedview` / `add` / `change` / `delete` object permissions. The writable fields match those the UI exposes:

- `owner` is read-only and is always set to the requesting user. A Saved View cannot be created on behalf of, or reassigned to, another user.
- `view` can only be set when the Saved View is created; it cannot be changed afterwards, as the stored `config` is specific to a single list view.
- `name`, `config`, `is_shared` and `is_global_default` are writable, and changing `is_global_default` requires the `extras.change_savedview` permission as described [above](#how-to-set-a-saved-view-as-global-default-for-all-users).

To set a Saved View as your own default view, send a `POST` to `/api/extras/saved-views/<uuid>/set-default/`, which requires no `extras.*_savedview` permissions. A `DELETE` to the same URL clears your default for that list view.
