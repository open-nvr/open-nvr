/**
 * Copyright (c) 2026 OpenNVR
 * This file is part of OpenNVR.
 * 
 * OpenNVR is free software: you can redistribute it and/or modify
 * it under the terms of the GNU Affero General Public License as published by
 * the Free Software Foundation, either version 3 of the License, or
 * (at your option) any later version.
 * 
 * OpenNVR is distributed in the hope that it will be useful,
 * but WITHOUT ANY WARRANTY; without even the implied warranty of
 * MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
 * GNU General Public License for more details.
 * 
 * You should have received a copy of the GNU Affero General Public License
 * along with OpenNVR.  If not, see <https://www.gnu.org/licenses/>.
 */

import { api } from '../lib/api'

type Tiers = { view: boolean; manage: boolean; hear: boolean }
export type GroupTiers = Tiers & { group_id: number }
export type CameraTiers = Tiers & { camera_id: number }

export const userService = {
  // Users
  getUsers: (params: Record<string, any> = {}) => api.get('/api/v1/users/', { params }),
  getUser: (userId: number) => api.get(`/api/v1/users/${userId}`),
  // Changing is_superuser (or creating a superuser) requires current MFA.
  updateUser: (userId: number, payload: any, mfaCode?: string) =>
    api.put(`/api/v1/users/${userId}`, payload, mfaCode ? { headers: { 'X-MFA-Code': mfaCode } } : undefined),
  createUser: (payload: any, mfaCode?: string) =>
    api.post('/api/v1/users/', payload, mfaCode ? { headers: { 'X-MFA-Code': mfaCode } } : undefined),
  // Soft deletion is reversible. Permanent deletion and reactivation require current MFA.
  deleteUser: (userId: number) => api.delete(`/api/v1/users/${userId}`),
  permanentlyDeleteUser: (userId: number, mfaCode: string) => api.delete(`/api/v1/users/${userId}/permanent`, { headers: { 'X-MFA-Code': mfaCode } }),
  activateUser: (userId: number, mfaCode: string) => api.post(`/api/v1/users/${userId}/activate`, undefined, { headers: { 'X-MFA-Code': mfaCode } }),
  // Remove another user's second factor: they enrol a new authenticator at next sign-in.
  resetUserMfa: (userId: number, mfaCode: string) => api.post(`/api/v1/users/${userId}/mfa/reset`, undefined, { headers: { 'X-MFA-Code': mfaCode } }),
  userMfaFactors: (userId: number) => api.get(`/api/v1/users/${userId}/mfa/factors`),
  // Per-user permission overrides (#1154): the result and source of every
  // permission, and setting allow / deny / inherit over the role.
  userPermissions: (userId: number) => api.get(`/api/v1/users/${userId}/permissions`),
  setUserPermissionOverrides: (userId: number, changes: Record<string, 'allow' | 'deny' | 'inherit'>) =>
    api.put(`/api/v1/users/${userId}/permission-overrides`, changes),
  // Camera access (#1154 step 4): one user's grants and what they can do,
  // and the users a camera owner or cameras.assign holder may give access to.
  // Roles held besides the primary one (#1154 step 6): set exactly.
  setUserExtraRoles: (userId: number, roleIds: number[]) =>
    api.put(`/api/v1/users/${userId}/roles`, { extra_role_ids: roleIds }),
  // Which of these roles, held together, add nothing over the others.
  roleOverlap: (roleIds: number[]) =>
    api.post('/api/v1/roles/overlap', { role_ids: roleIds }),
  userCameras: (userId: number) => api.get(`/api/v1/users/${userId}/cameras`),
  // Time-limited access (RBAC P6-4): end dates on what one person was given.
  getUserAccessExpiry: (userId: number) => api.get(`/api/v1/users/${userId}/access-expiry`),
  setUserAccessExpiry: (userId: number, kind: string, key: string, expiresAt: string | null) =>
    api.put(`/api/v1/users/${userId}/access-expiry`, { kind, key, expires_at: expiresAt }),
  assignableUsers: (params: { q?: string; limit?: number }) => api.get('/api/v1/users/assignable', { params }),
  setUserMfaFactor: (userId: number, factorId: number, enabled: boolean, mfaCode: string) =>
    api.patch(`/api/v1/users/${userId}/mfa/factors/${factorId}`, { enabled }, { headers: { 'X-MFA-Code': mfaCode } }),
  removeUserMfaFactor: (userId: number, factorId: number, mfaCode: string) =>
    api.delete(`/api/v1/users/${userId}/mfa/factors/${factorId}`, { headers: { 'X-MFA-Code': mfaCode } }),
  
  // Roles
  getRoles: () => api.get('/api/v1/roles/'),
  // Delegated administration (superuser only): whether users.*, roles.* and
  // permissions.manage act for non-superusers, and who holds full access.
  getDelegation: () => api.get('/api/v1/admin/delegation'),
  setDelegation: (enabled: boolean) => api.put('/api/v1/admin/delegation', { enabled }),
  createRole: (payload: { name: string; description?: string }) => api.post('/api/v1/roles/', payload),
  updateRole: (roleId: number, payload: { name?: string; description?: string }) => api.put(`/api/v1/roles/${roleId}`, payload),
  deleteRole: (roleId: number) => api.delete(`/api/v1/roles/${roleId}`),
  // Camera groups: named sets of cameras ("All cameras" is built in and
  // holds every camera). Roles and people are given groups, and roles
  // single cameras, per tier. Changing them is superuser-only.
  getCameraGroups: () => api.get('/api/v1/camera-groups/'),
  // Group names for the Cameras page filter (anyone who sees cameras).
  getCameraGroupNames: () => api.get('/api/v1/camera-groups/names'),
  addCamerasToGroup: (groupId: number, cameraIds: number[]) =>
    api.post(`/api/v1/camera-groups/${groupId}/cameras`, { camera_ids: cameraIds }),
  getRoleCameraAccess: (roleId: number) => api.get(`/api/v1/camera-groups/access/roles/${roleId}`),
  setRoleCameraAccess: (roleId: number, body: { groups: GroupTiers[]; cameras: CameraTiers[] }) =>
    api.put(`/api/v1/camera-groups/access/roles/${roleId}`, body),
  getUserCameraGroups: (userId: number) => api.get(`/api/v1/camera-groups/access/users/${userId}`),
  setUserCameraGroups: (userId: number, groups: GroupTiers[]) =>
    api.put(`/api/v1/camera-groups/access/users/${userId}`, { groups }),
  createCameraGroup: (body: { name: string; description?: string; camera_ids: number[] }) =>
    api.post('/api/v1/camera-groups/', body),
  updateCameraGroup: (groupId: number, body: { name?: string; description?: string; camera_ids?: number[] }) =>
    api.put(`/api/v1/camera-groups/${groupId}`, body),
  deleteCameraGroup: (groupId: number) => api.delete(`/api/v1/camera-groups/${groupId}`),
  setCameraGroupRole: (groupId: number, roleId: number, tiers: { view: boolean; manage: boolean; hear: boolean }) =>
    api.put(`/api/v1/camera-groups/${groupId}/roles/${roleId}`, tiers),
  setCameraGroupUser: (groupId: number, userId: number, tiers: { view: boolean; manage: boolean; hear: boolean }) =>
    api.put(`/api/v1/camera-groups/${groupId}/users/${userId}`, tiers),

  // Permissions
  getPermissions: () => api.get('/api/v1/permissions/'),
  createPermission: (payload: { name: string; description?: string }) => api.post('/api/v1/permissions/', payload),
  updatePermission: (permissionId: number, payload: { name?: string; description?: string }) => api.put(`/api/v1/permissions/${permissionId}`, payload),
  deletePermission: (permissionId: number) => api.delete(`/api/v1/permissions/${permissionId}`),
  getRolePermissions: (roleId: number) => api.get(`/api/v1/permissions/roles/${roleId}`),
  setRolePermissions: (roleId: number, permissionIds: number[]) => api.put(`/api/v1/permissions/roles/${roleId}`, { permission_ids: permissionIds }),
  getEnforcementMigrations: () => api.get('/api/v1/permissions/enforcement-migrations'),
  revertEnforcementMigration: (id: string, change?: number) =>
    api.post(`/api/v1/permissions/enforcement-migrations/${encodeURIComponent(id)}/revert`, null,
      { params: change === undefined ? {} : { change } }),

  // Self
  usersMe: () => api.get('/api/v1/users/me'),
  // A new password or e-mail address carries current_password in the body
  // and, once the account has an authenticator, a code in X-MFA-Code.
  updateUsersMe: (payload: any, mfaCode?: string) =>
    api.put('/api/v1/users/me', payload, mfaCode ? { headers: { 'X-MFA-Code': mfaCode } } : undefined),

  // Password Policy
  getPasswordPolicy: () => api.get('/api/v1/password-policy/'),
  updatePasswordPolicy: (payload: any) => api.put('/api/v1/password-policy/', payload),
  // Who must use two-step sign-in. Changing it needs the admin's password
  // and a current code (or, for an admin without MFA, a "pw:" confirmation).
  getMfaPolicy: () => api.get('/api/v1/password-policy/mfa'),
  updateMfaPolicy: (policy: 'required' | 'admins' | 'optional', currentPassword: string, mfaCode?: string) =>
    api.put('/api/v1/password-policy/mfa', { policy, current_password: currentPassword },
      mfaCode ? { headers: { 'X-MFA-Code': mfaCode } } : undefined),
}
