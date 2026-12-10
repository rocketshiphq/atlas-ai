// ============================================
// Workspace Admin
// ============================================

let currentWorkspaceBillingStatus = null;

async function initWorkspaceAdmin(authStatus) {
    const card = document.getElementById('workspace-access-card');
    wireWorkspaceAdminControls();

    try {
        let statusUrl = '/api/workspace/status';
        const billingResponse = await fetch(statusUrl, {
            cache: 'no-store',
            credentials: 'same-origin',
        });
        const billing = await billingResponse.json();
        if (!billingResponse.ok) throw new Error(billing.detail || 'Billing status failed');
        const workspace = billing.workspace || billing;
        if (card) renderWorkspaceSummary(workspace, billing.stripe, authStatus);

        if (authStatus?.workspace?.capabilities?.member_admin === true) {
            document.getElementById('workspace-admin-panel')?.classList.remove('hidden');
            await loadWorkspaceAdmin();
        }
    } catch (error) {
        const summary = document.getElementById('workspace-access-summary');
        if (summary) summary.textContent = 'Workspace access could not be loaded.';
    }
}


function renderWorkspaceSummary(workspace, stripe, authStatus) {
    const summary = document.getElementById('workspace-access-summary');
    const currentUser = document.getElementById('workspace-current-user');
    const roleBadge = document.getElementById('workspace-role-badge');
    const seatBadge = document.getElementById('workspace-seat-badge');
    const billingBadge = document.getElementById('workspace-billing-badge');
    const checkoutSeats = document.getElementById('workspace-checkout-seats');

    if (!workspace) return;
    currentWorkspaceBillingStatus = workspace.billing_status || null;

    if (summary) {
        const accessLabel = workspace.billing_status === 'internal'
            ? 'has complimentary access'
            : `is ${workspace.billing_status}`;
        summary.textContent = `${workspace.workspace_name} ${accessLabel}. Access mode: ${workspace.access_mode}.`;
    }
    if (currentUser) {
        const metaId = authStatus?.meta_user_id || workspace.meta_user_id;
        currentUser.textContent = metaId ? `Your Meta user ID: ${metaId}` : '';
    }
    if (roleBadge) {
        roleBadge.textContent = `Role: ${workspace.role}`;
        roleBadge.className = workspace.can_manage_billing
            ? 'px-2 py-1 rounded bg-blue-100 text-blue-800'
            : 'px-2 py-1 rounded bg-gray-100 text-gray-700';
    }
    if (seatBadge) {
        seatBadge.textContent = `Seats: ${workspace.seat_count}/${workspace.seat_limit}`;
    }
}

function wireWorkspaceAdminControls() {
    const saveBtn = document.getElementById('workspace-member-save');

    if (saveBtn && !saveBtn.dataset.wired) {
        saveBtn.dataset.wired = 'true';
        saveBtn.addEventListener('click', saveWorkspaceMember);
    }
}

async function loadWorkspaceAdmin() {
    const response = await fetch('/api/workspace/admin', {
        cache: 'no-store',
        credentials: 'same-origin',
    });
    const data = await response.json();
    if (!response.ok) {
        throw new Error(data.detail || 'Workspace admin failed');
    }
    renderWorkspaceMembers(data.members || []);
    const note = document.getElementById('workspace-admin-note');
    if (note && data.workspace) {
        note.textContent = `${data.workspace.seat_count}/${data.workspace.seat_limit} seats are active. Invite users by Meta user ID.`;
    }
}

function renderWorkspaceMembers(members) {
    const list = document.getElementById('workspace-members-list');
    if (!list) return;
    if (!members.length) {
        list.innerHTML = '<div class="p-3 text-sm text-gray-500">No persisted members yet.</div>';
        return;
    }
    list.replaceChildren(...members.map(member => {
        const row = document.createElement('div');
        row.className = 'p-3 flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between';
        const identity = document.createElement('div');
        identity.className = 'min-w-0';
        const name = document.createElement('div');
        name.className = 'text-sm font-medium text-gray-800 truncate';
        name.textContent = member.name || member.meta_user_id;
        const details = document.createElement('div');
        details.className = 'text-xs text-gray-500';
        details.textContent = `${member.meta_user_id} · ${member.role}`;
        identity.append(name, details);

        const actions = document.createElement('div');
        actions.className = 'flex gap-2';
        const edit = document.createElement('button');
        edit.type = 'button';
        edit.className = 'px-2 py-1 text-xs rounded bg-gray-100 text-gray-700 hover:bg-gray-200';
        edit.textContent = 'Edit';
        edit.addEventListener('click', () => editWorkspaceMember(member.meta_user_id, member.name || '', member.role));
        const remove = document.createElement('button');
        remove.type = 'button';
        remove.className = 'px-2 py-1 text-xs rounded bg-red-50 text-red-700 hover:bg-red-100';
        remove.textContent = 'Remove';
        remove.addEventListener('click', () => removeWorkspaceMember(member.meta_user_id));
        actions.append(edit, remove);
        row.append(identity, actions);
        return row;
    }));
}

function editWorkspaceMember(metaUserId, name, role) {
    document.getElementById('workspace-member-id').value = metaUserId;
    document.getElementById('workspace-member-name').value = name;
    document.getElementById('workspace-member-role').value = role;
}

async function saveWorkspaceMember() {
    const metaUserId = document.getElementById('workspace-member-id')?.value.trim();
    const name = document.getElementById('workspace-member-name')?.value.trim();
    const role = document.getElementById('workspace-member-role')?.value;
    if (!metaUserId) {
        showToast('Enter a Meta user ID before saving.', 'warning');
        return;
    }

    const { response, data } = await apiMutation('/api/workspace/admin/members', {
        body: { meta_user_id: metaUserId, name, role },
    });
    if (!response.ok) {
        showToast(data.detail || 'Could not save workspace member.', 'error', 7000);
        return;
    }
    document.getElementById('workspace-member-id').value = '';
    document.getElementById('workspace-member-name').value = '';
    renderWorkspaceMembers(data.members || []);
    showToast('Workspace member saved.', 'success');
}

async function removeWorkspaceMember(metaUserId) {
    const { response, data } = await apiMutation(`/api/workspace/admin/members/${encodeURIComponent(metaUserId)}`, {
        method: 'DELETE',
    });
    if (!response.ok) {
        showToast(data.detail || 'Could not remove workspace member.', 'error', 7000);
        return;
    }
    renderWorkspaceMembers(data.members || []);
    showToast('Workspace member removed.', 'success');
}

