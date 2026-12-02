# User Groups

User Groups allow Nautobot administrators (users with the `is_staff` flag set on their user account) to organize users into collections that share common permissions and can be assigned to approval workflows.

## Accessing User Groups

1. Open the **User dropdown menu** in the top-right corner and select **Admin**.
   ![Admin dropdown](../../../media/development/users/groups/admin-drop-down-light.webp#only-light){ .on-glb }
   ![Admin dropdown](../../../media/development/users/groups/admin-drop-down-dark.webp#only-dark){ .on-glb }

2. In the **Users** section, select **Groups > Add** or **Groups > Edit**.
   ![Users section](../../../media/development/users/groups/admin-user-section-light.webp#only-light){ .on-glb }
   ![Users section](../../../media/development/users/groups/admin-user-section-dark.webp#only-dark){ .on-glb }
   [//]: # "`https://next.demo.nautobot.com/admin/`"

## Adding a Group

1. Click **Add Group**.  
2. Enter a **Group Name**.  
3. Assign one or more **Permissions** to the group.  
    - Each permission defines what actions members of this group can perform on specific object types.  
    - For details on creating and managing permissions, see [Permissions](./objectpermission.md).  

   ![Add Group form](../../../media/development/users/groups/user-groups_light.webp#only-light){ .on-glb }
   ![Add Group form](../../../media/development/users/groups/user-groups_dark.webp#only-dark){ .on-glb }
   [//]: # "`https://next.demo.nautobot.com/admin/users/admingroup/add/`"

## Using Groups

- Groups are also used in [Approval Workflow Stage Definitions](../approval-workflow.md#approvalworkflowstagedefinition) to control
which users are eligible approvers for a given stage.
- A user must belong to the specified approver group _and_ have the required permissions in order to approve or deny workflow stages.
