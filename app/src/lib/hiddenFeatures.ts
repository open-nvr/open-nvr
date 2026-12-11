// Features that exist in the server but are kept out of the dashboard for now.
//
// Two-person footage approval (RBAC P6-5) is hidden: its page is out of the
// menu, the server gate is off unless OPENNVR_FOOTAGE_APPROVAL=1, and its one
// permission would only puzzle someone reading a role. The permission is
// hidden from the lists, not removed: saving a role keeps whatever it held.
export const HIDDEN_PERMISSIONS: ReadonlySet<string> = new Set(['recordings.approve'])

export const isShownPermission = (p: { name: string }) => !HIDDEN_PERMISSIONS.has(p.name)
