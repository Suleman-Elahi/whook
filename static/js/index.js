console.log('Initializing WebSocket connection...');
// Shared pattern: single reconnect timer with backoff; stops on auth close or logout.
let ws = null;
let reconnectTimer = null;
let reconnectDelay = 2000;
let socketClosedAuth = false;
let webhookToDelete = null;

function scheduleReconnect(connectFn) {
    if (reconnectTimer || socketClosedAuth) return;
    reconnectTimer = setTimeout(() => {
        reconnectTimer = null;
        reconnectDelay = Math.min(reconnectDelay * 2, 30000);
        connectFn();
    }, reconnectDelay);
}

function connectWebSocket() {
    const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    const wsUrl = `${protocol}//${window.location.host}/ws`;

    if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) return;
    ws = new WebSocket(wsUrl);

    ws.onopen = function() {
        reconnectDelay = 2000;
    };

    ws.onclose = function(event) {
        // 4401/4403 = not authenticated: reconnecting is pointless.
        if (event.code === 4401 || event.code === 4403) {
            socketClosedAuth = true;
            return;
        }
        scheduleReconnect(connectWebSocket);
    };
    
    ws.onmessage = function(event) {
        try {
            const data = JSON.parse(event.data);
            
            if (data.type === 'new_webhook_request') {
                // Update the request count for the specific webhook
                const webhookCard = document.querySelector(`[data-webhook-url="${data.webhook_url}"]`);
                if (webhookCard) {
                    const totalStat = webhookCard.querySelector('.webhook-stat:last-child strong');
                    if (totalStat) {
                        const currentCount = parseInt(totalStat.textContent) || 0;
                        totalStat.textContent = currentCount + 1;
                    }
                }
            }
        } catch (e) {
            console.error('Error parsing WebSocket message:', e);
        }
    };
}

// Initialize connection
connectWebSocket();

// Convert UTC timestamps to local time
function formatLocalTime(utcString) {
    const date = new Date(utcString);
    return date.toLocaleString(undefined, {
        month: 'short',
        day: 'numeric',
        year: 'numeric',
        hour: '2-digit',
        minute: '2-digit'
    });
}

// DOM Ready
document.addEventListener('DOMContentLoaded', function() {
    // Convert all UTC timestamps to local time
    document.querySelectorAll('.last-activity-time[data-utc]').forEach(el => {
        const utc = el.dataset.utc;
        if (utc) {
            el.textContent = formatLocalTime(utc);
        }
    });

    const createDialog = document.querySelector('.create-dialog');
    const deleteDialog = document.querySelector('.delete-dialog');
    const successAlert = document.querySelector('.success-alert');
    const warningAlert = document.querySelector('.warning-alert');
    const dangerAlert = document.querySelector('.danger-alert');
    
    // Create webhook buttons
    const createWebhookBtn = document.getElementById('create-webhook-btn');
    const emptyCreateBtn = document.getElementById('empty-create-btn');
    const cancelCreateBtn = document.querySelector('.cancel-create');
    const confirmCreateBtn = document.querySelector('.confirm-create');
    
    // Open create dialog
    function openCreateDialog() {
        createDialog.show();
        document.getElementById('webhook-name').value = '';
        document.getElementById('webhook-url-preview').style.display = 'none';
        document.querySelector('.confirm-create').style.display = '';
        document.querySelector('.dialog-done').style.display = 'none';
        const nameError = document.getElementById('webhook-name-error');
        if (nameError) nameError.style.display = 'none';
    }
    
    if (createWebhookBtn) {
        createWebhookBtn.addEventListener('click', openCreateDialog);
    }
    
    if (emptyCreateBtn) {
        emptyCreateBtn.addEventListener('click', openCreateDialog);
    }
    
    // Cancel create
    if (cancelCreateBtn) {
        cancelCreateBtn.addEventListener('click', () => {
            createDialog.hide();
        });
    }

    const doneBtn = document.querySelector('.dialog-done');
    if (doneBtn) {
        doneBtn.addEventListener('click', () => {
            createDialog.hide();
            location.reload();
        });
    }
    
    // Confirm create
    if (confirmCreateBtn) {
        confirmCreateBtn.addEventListener('click', () => {
            const nameInput = document.getElementById('webhook-name');
            const name = nameInput.value.trim();
            const nameError = document.getElementById('webhook-name-error');

            if (!name) {
                if (nameError) {
                    nameError.textContent = 'Please enter a webhook name';
                    nameError.style.display = 'block';
                }
                nameInput.focus();
                return;
            }
            if (nameError) nameError.style.display = 'none';

            confirmCreateBtn.loading = true;

            fetch('/add_webhook', {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json'
                },
                body: JSON.stringify({ name })
            })
            .then(async response => {
                const data = await response.json().catch(() => ({}));
                if (!response.ok) throw new Error(data.detail || 'Failed to create webhook');
                return data;
            })
            .then(data => {
                // Show generated URL and keep the dialog open so it can be copied.
                document.getElementById('generated-url').textContent = data.url;
                document.getElementById('copy-generated-url').setAttribute('value', data.url);
                document.getElementById('webhook-url-preview').style.display = 'block';
                document.querySelector('.confirm-create').style.display = 'none';
                document.querySelector('.dialog-done').style.display = '';
                document.getElementById('success-message').textContent = `Webhook "${data.name}" created successfully!`;
                successAlert.toast();
            })
            .catch(error => {
                console.error('Error creating webhook:', error);
                if (nameError) {
                    nameError.textContent = error.message || 'Failed to create webhook';
                    nameError.style.display = 'block';
                }
            })
            .finally(() => {
                confirmCreateBtn.loading = false;
            });
        });
    }
    
    // Delete webhook
    const deleteButtons = document.querySelectorAll('.delete-webhook-btn');
    const cancelDeleteBtn = document.querySelector('.cancel-delete');
    const confirmDeleteBtn = document.querySelector('.confirm-delete');
    
    deleteButtons.forEach(btn => {
        btn.addEventListener('click', (e) => {
            e.preventDefault();
            webhookToDelete = btn.dataset.webhookUrl;
            deleteDialog.show();
        });
    });
    
    if (cancelDeleteBtn) {
        cancelDeleteBtn.addEventListener('click', () => {
            deleteDialog.hide();
            webhookToDelete = null;
        });
    }
    
    if (confirmDeleteBtn) {
        confirmDeleteBtn.addEventListener('click', () => {
            if (!webhookToDelete) return;
            
            confirmDeleteBtn.loading = true;
            
            fetch('/delete', {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json'
                },
                body: JSON.stringify({ url: webhookToDelete })
            })
            .then(response => {
                if (response.ok) {
                    const card = document.querySelector(`[data-webhook-url="${webhookToDelete}"]`);
                    if (card) {
                        card.remove();
                    }
                    deleteDialog.hide();
                    dangerAlert.toast();
                    webhookToDelete = null;
                } else {
                    console.error('Error deleting webhook:', response.status);
                }
            })
            .catch(error => {
                console.error('Error deleting webhook:', error);
            })
            .finally(() => {
                confirmDeleteBtn.loading = false;
            });
        });
    }
    
    // Toggle webhook status (idempotent: send the desired state)
    const toggles = document.querySelectorAll('.webhook-toggle');
    toggles.forEach(toggle => {
        toggle.addEventListener('sl-change', (e) => {
            const webhookUrl = toggle.dataset.webhookUrl;
            const isActive = e.target.checked;

            fetch('/pause', {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json'
                },
                body: JSON.stringify({ url: webhookUrl, active: isActive })
            })
            .then(response => response.json())
            .then(data => {
                if (data.status !== undefined) {
                    // Update badge
                    const card = document.querySelector(`[data-webhook-url="${webhookUrl}"]`);
                    if (card) {
                        const badge = card.querySelector('sl-badge');
                        if (data.status) {
                            badge.variant = 'success';
                            badge.textContent = 'ACTIVE';
                            successAlert.toast();
                        } else {
                            badge.variant = 'warning';
                            badge.textContent = 'PAUSED';
                            warningAlert.toast();
                        }
                    }
                }
            })
            .catch(error => {
                console.error('Error toggling webhook:', error);
                // Revert toggle on error
                toggle.checked = !isActive;
            });
        });
    });
    
    // sl-copy-button handles copying natively; no custom handler needed.

    // Search is server-side (form GET with ?q=); no client-side filter needed.
});
