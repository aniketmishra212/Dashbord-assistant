import React, { useCallback, useEffect, useState } from 'react';
import { Building2, Copy, Key, Plus, Shield, Trash2, Users } from 'lucide-react';
import { apiFetch } from '../lib/api';
import { useAuth } from '../context/AuthContext';
import { useToast } from '../context/ToastContext';

const ALL_SCOPES = [
  { id: 'read:dashboards', label: 'Read dashboards' },
  { id: 'write:dashboards', label: 'Write dashboards' },
  { id: 'read:datasets', label: 'Read datasets' },
  { id: 'write:datasets', label: 'Write datasets' },
  { id: 'export:data', label: 'Export data' },
  { id: 'use:assistant', label: 'NL assistant' },
  { id: 'read:org', label: 'Read org' },
  { id: 'read:audit_logs', label: 'Audit logs' },
];

export const SettingsPage: React.FC = () => {
  const { user, refreshUser, logout, switchOrg } = useAuth();
  const { notify } = useToast();

  const [fullName, setFullName] = useState(user?.full_name || '');
  const [newOrgName, setNewOrgName] = useState('');
  const [members, setMembers] = useState<any[]>([]);
  const [apiKeys, setApiKeys] = useState<any[]>([]);
  const [auditLogs, setAuditLogs] = useState<any[]>([]);
  const [newKeyName, setNewKeyName] = useState('');
  const [selectedScopes, setSelectedScopes] = useState<string[]>(['read:dashboards', 'read:datasets']);
  const [createdKeySecret, setCreatedKeySecret] = useState<string | null>(null);
  const [inviteEmail, setInviteEmail] = useState('');
  const [inviteRole, setInviteRole] = useState<'admin' | 'analyst' | 'viewer'>('analyst');

  const isAdmin = user?.active_role === 'owner' || user?.active_role === 'admin';

  const loadAdmin = useCallback(async () => {
    try {
      const m = await apiFetch('/auth/organizations/members');
      setMembers(m);
      if (isAdmin) {
        const [keys, logs] = await Promise.all([
          apiFetch('/auth/api-keys'),
          apiFetch('/auth/audit-logs?limit=30'),
        ]);
        setApiKeys(keys);
        setAuditLogs(logs);
      }
    } catch {
      // viewer role lacks admin endpoints
    }
  }, [isAdmin]);

  useEffect(() => {
    loadAdmin();
  }, [loadAdmin]);

  const updateProfile = async (e: React.FormEvent) => {
    e.preventDefault();
    try {
      await apiFetch('/auth/me', { method: 'PATCH', body: JSON.stringify({ full_name: fullName }) });
      await refreshUser();
      notify('Profile updated', 'success');
    } catch (err: any) {
      notify(err.message || 'Could not update profile', 'error');
    }
  };

  const createOrg = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!newOrgName.trim()) return;
    try {
      const org = await apiFetch('/auth/organizations', { method: 'POST', body: JSON.stringify({ name: newOrgName.trim() }) });
      setNewOrgName('');
      await switchOrg(org.id);
      notify(`Created organization "${org.name}"`, 'success');
    } catch (err: any) {
      notify(err.message || 'Could not create organization', 'error');
    }
  };

  const toggleScope = (scope: string) => {
    setSelectedScopes((prev) =>
      prev.includes(scope) ? prev.filter((s) => s !== scope) : [...prev, scope],
    );
  };

  const createKey = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!newKeyName.trim() || selectedScopes.length === 0) {
      notify('Enter a key name and select at least one scope.', 'error');
      return;
    }
    try {
      const res = await apiFetch('/auth/api-keys', {
        method: 'POST',
        body: JSON.stringify({ name: newKeyName.trim(), scopes: selectedScopes }),
      });
      setCreatedKeySecret(res.api_key);
      setNewKeyName('');
      notify('API key created — copy it now, it will not be shown again.', 'success');
      loadAdmin();
    } catch (err: any) {
      notify(err.message || 'Could not create API key', 'error');
    }
  };

  const revokeKey = async (id: string) => {
    try {
      await apiFetch(`/auth/api-keys/${id}`, { method: 'DELETE' });
      notify('API key revoked', 'info');
      loadAdmin();
    } catch (err: any) {
      notify(err.message || 'Could not revoke API key', 'error');
    }
  };

  const addMember = async (e: React.FormEvent) => {
    e.preventDefault();
    try {
      await apiFetch('/auth/organizations/members', {
        method: 'POST',
        body: JSON.stringify({ email: inviteEmail, role: inviteRole }),
      });
      setInviteEmail('');
      notify('Member added to organization', 'success');
      loadAdmin();
    } catch (err: any) {
      notify(err.message || 'Could not add member', 'error');
    }
  };

  const removeMember = async (memberId: string, name: string) => {
    if (!confirm(`Remove ${name} from this organization?`)) return;
    try {
      await apiFetch(`/auth/organizations/members/${memberId}`, { method: 'DELETE' });
      notify('Member removed', 'info');
      loadAdmin();
    } catch (err: any) {
      notify(err.message || 'Could not remove member', 'error');
    }
  };

  const deleteAccount = async () => {
    if (!confirm('Are you sure you want to permanently deactivate and delete your account?')) return;
    try {
      await apiFetch('/auth/me', { method: 'DELETE' });
      await logout();
    } catch (err: any) {
      notify(err.message || 'Could not delete account', 'error');
    }
  };

  return (
    <div className="max-w-4xl space-y-6">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight text-ink">Settings &amp; Security</h1>
        <p className="text-sm text-ink-muted mt-0.5">Manage your profile, organizations, RBAC, scoped API keys, and audit logs</p>
      </div>

      {/* Profile */}
      <form onSubmit={updateProfile} className="dv-card p-6 space-y-4">
        <h2 className="text-sm font-semibold text-ink">Account Profile</h2>
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
          <div>
            <label className="text-xs text-ink-secondary">Full name</label>
            <input value={fullName} onChange={(e) => setFullName(e.target.value)} className="dv-input mt-1" />
          </div>
          <div>
            <label className="text-xs text-ink-secondary">Email</label>
            <input readOnly value={user?.email || ''} className="dv-input mt-1 opacity-70" />
          </div>
        </div>
        <div className="flex items-center justify-between pt-2">
          <span className="text-xs text-ink-muted">
            Role: <b className="text-ink capitalize">{user?.active_role}</b> • Email verified:{' '}
            <b className={user?.email_verified ? 'text-emerald-500' : 'text-amber-500'}>
              {user?.email_verified ? 'Yes' : 'Pending'}
            </b>
          </span>
          <button type="submit" className="dv-btn-primary text-xs">Save profile</button>
        </div>
      </form>

      {/* Create Organization */}
      <form onSubmit={createOrg} className="dv-card p-6 space-y-3">
        <div className="flex items-center gap-2">
          <Building2 className="w-4 h-4 text-brand-500" />
          <h2 className="text-sm font-semibold text-ink">Create Organization</h2>
        </div>
        <div className="flex gap-2">
          <input value={newOrgName} onChange={(e) => setNewOrgName(e.target.value)} placeholder="New organization name..." className="dv-input flex-1 text-xs" minLength={2} />
          <button type="submit" className="dv-btn-secondary text-xs"><Plus className="w-3.5 h-3.5" /> Create</button>
        </div>
      </form>

      {/* Organization Members */}
      <div className="dv-card p-6 space-y-4">
        <div className="flex items-center gap-2">
          <Users className="w-4 h-4 text-brand-500" />
          <h2 className="text-sm font-semibold text-ink">Organization Members</h2>
        </div>
        <div className="space-y-2">
          {members.map((m) => (
            <div key={m.id} className="flex items-center justify-between text-xs p-2.5 rounded-lg border border-line">
              <div>
                <p className="font-medium text-ink">{m.full_name}</p>
                <p className="text-ink-muted">{m.email}</p>
              </div>
              <div className="flex items-center gap-2">
                <span className="dv-badge capitalize">{m.role}</span>
                {isAdmin && m.role !== 'owner' && (
                  <button onClick={() => removeMember(m.id, m.full_name)} className="text-rose-400 hover:underline flex items-center gap-1">
                    <Trash2 className="w-3 h-3" /> Remove
                  </button>
                )}
              </div>
            </div>
          ))}
        </div>
        {isAdmin && (
          <form onSubmit={addMember} className="flex flex-col sm:flex-row gap-2 pt-2">
            <input required type="email" value={inviteEmail} onChange={(e) => setInviteEmail(e.target.value)} placeholder="Existing user email..." className="dv-input flex-1 text-xs" />
            <select value={inviteRole} onChange={(e) => setInviteRole(e.target.value as any)} className="dv-input sm:w-32 text-xs">
              <option value="viewer">Viewer</option>
              <option value="analyst">Analyst</option>
              <option value="admin">Admin</option>
            </select>
            <button type="submit" className="dv-btn-secondary text-xs"><Plus className="w-3.5 h-3.5" /> Add member</button>
          </form>
        )}
      </div>

      {/* API Keys */}
      {isAdmin && (
        <div className="dv-card p-6 space-y-4">
          <div className="flex items-center gap-2">
            <Key className="w-4 h-4 text-amber-500" />
            <h2 className="text-sm font-semibold text-ink">Scoped API Keys</h2>
          </div>
          <form onSubmit={createKey} className="space-y-3">
            <div className="flex gap-2">
              <input value={newKeyName} onChange={(e) => setNewKeyName(e.target.value)} placeholder="Key name (e.g. BI Sync)" className="dv-input flex-1 text-xs" />
              <button type="submit" className="dv-btn-primary text-xs">Generate key</button>
            </div>
            <div className="flex flex-wrap gap-2">
              {ALL_SCOPES.map((s) => (
                <label key={s.id} className="flex items-center gap-1.5 text-[11px] px-2 py-1 rounded border border-line bg-surface-muted/50 cursor-pointer text-ink-secondary">
                  <input type="checkbox" checked={selectedScopes.includes(s.id)} onChange={() => toggleScope(s.id)} className="rounded" />
                  {s.label}
                </label>
              ))}
            </div>
          </form>
          {createdKeySecret && (
            <div className="p-3 rounded-lg bg-emerald-500/10 border border-emerald-500/30 flex items-center gap-2">
              <code className="text-xs font-mono flex-1 break-all text-ink">{createdKeySecret}</code>
              <button onClick={() => { navigator.clipboard.writeText(createdKeySecret); notify('Copied API key', 'success'); }} className="dv-btn-secondary py-1 px-2 text-xs">
                <Copy className="w-3.5 h-3.5" />
              </button>
            </div>
          )}
          <div className="space-y-2">
            {apiKeys.map((k) => (
              <div key={k.id} className="flex items-center justify-between text-xs p-2.5 rounded-lg border border-line">
                <div className="space-y-0.5">
                  <div>
                    <span className="font-medium text-ink">{k.name}</span>
                    <span className="ml-2 font-mono text-ink-muted">{k.key_prefix}…</span>
                  </div>
                  <div className="text-[10px] text-ink-muted font-mono">{(k.scopes || []).join(', ')}</div>
                </div>
                {k.revoked_at ? (
                  <span className="text-rose-400">Revoked</span>
                ) : (
                  <button onClick={() => revokeKey(k.id)} className="text-rose-400 hover:underline flex items-center gap-1">
                    <Trash2 className="w-3 h-3" /> Revoke
                  </button>
                )}
              </div>
            ))}
          </div>
        </div>
      )}

      {/* Audit Logs */}
      {isAdmin && (
        <div className="dv-card p-6 space-y-3">
          <div className="flex items-center gap-2">
            <Shield className="w-4 h-4 text-emerald-500" />
            <h2 className="text-sm font-semibold text-ink">Recent Security Audit Logs</h2>
          </div>
          <div className="overflow-x-auto border border-line rounded-lg max-h-64">
            <table className="w-full text-xs text-left">
              <thead className="bg-surface-muted/70 text-ink-muted uppercase text-[10px]">
                <tr>
                  <th className="px-3 py-2">Time</th>
                  <th className="px-3 py-2">Action</th>
                  <th className="px-3 py-2">Resource</th>
                  <th className="px-3 py-2">IP</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-line">
                {auditLogs.map((l) => (
                  <tr key={l.id}>
                    <td className="px-3 py-2 font-mono text-[11px] text-ink-muted whitespace-nowrap">{new Date(l.created_at).toLocaleString()}</td>
                    <td className="px-3 py-2 font-mono text-ink">{l.action}</td>
                    <td className="px-3 py-2 text-ink-secondary">{l.resource_type}</td>
                    <td className="px-3 py-2 font-mono text-ink-muted">{l.ip_address || '—'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      <div className="dv-card p-6 border-rose-500/30 flex items-center justify-between gap-4">
        <div>
          <h3 className="text-sm font-semibold text-rose-400">Delete Account</h3>
          <p className="text-xs text-ink-muted">Deactivate your account and revoke all active sessions, API keys, and share links.</p>
        </div>
        <button onClick={deleteAccount} className="dv-btn-danger text-xs shrink-0">Delete account</button>
      </div>
    </div>
  );
};
