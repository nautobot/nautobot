Fixed the "Convert to contact/team record" form for Locations accepting a Status or Role that the user did not have permission to view.
Fixed the "Convert to contact/team record" form for Locations allowing users to create a Contact, Team or Contact Association outside their add permission constraints.
Fixed the Circuit Termination create form loading the parent Circuit from the URL without checking that the user had permission to view it.
Fixed the Rack Reservation create form loading the Rack from the `rack` query parameter without checking that the user had permission to view it.
Fixed "select all" in the Static Assignment to Dynamic Groups form adding or removing group memberships for objects that the user did not have permission to view.
Fixed the Image Attachment create form attaching images to objects that the user did not have permission to view.
Fixed the Static Group Associations REST API returning associations outside the user's view permission constraints when filtered by `dynamic_group`.
Fixed the object notes REST API endpoint and the Notes tab listing notes that the user did not have permission to view.
Fixed the number on the Notes tab badge including notes that the user did not have permission to view.
Fixed the object notes REST API endpoint creating notes outside the user's add permission constraints.
Fixed the Virtual Chassis "Add Member" form adding Devices that the user did not have permission to change. Adding a member now requires the `dcim.change_device` permission as well as `dcim.change_virtualchassis`.
Fixed the Saved View edit, "Update Config" and delete actions ignoring the user's permission constraints when changing or deleting another user's Saved View.
Fixed the Saved Views REST API allowing users to create a global default Saved View outside their change permission constraints.
Fixed the Job run form pre-filling inputs from a Job Result that the user did not have permission to view.
Fixed the API token create, edit and delete forms accepting changes from users without the matching token permission. The UI now requires `users.add_token`, `users.change_token` and `users.delete_token` for these actions, as the REST API already did.
Fixed the API token create, edit and delete forms ignoring the user's token permission constraints, which the REST API already enforced.
Fixed the New Contact and New Team forms creating a Contact Association without the user's permission to add it, or for an object that the user did not have permission to view.
Fixed the approve and deny actions for approval workflow stages, in the UI and the REST API, accepting a decision from a user without change permission on the object under review.
Fixed the Saved Views REST API and the Saved View edit form allowing users to replace a list view's global default Saved View without permission to change that existing default.
