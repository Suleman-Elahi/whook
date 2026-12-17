let ws = null;
let reconnectTimer = null;
let reconnectDelay = 2000;
let socketClosedAuth = false;
let currentRequestData = null;
let requestAbort = null;

function scheduleReconnect() {
    if (reconnectTimer || socketClosedAuth) return;
    reconnectTimer = setTimeout(() => {
        reconnectTimer = null;
        reconnectDelay = Math.min(reconnectDelay * 2, 30000);
        connectWebSocket();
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
        if (event.code === 4401 || event.code === 4403) {
            socketClosedAuth = true;
            return;
        }
        scheduleReconnect();
    };

    ws.onmessage = function(event) {
        try {
            const data = JSON.parse(event.data);

            if (data.type === 'new_webhook_request') {
                const webhookId = document.body.dataset.webhookId;
                const receivedId = String(data.webhook_id);

                if (receivedId === webhookId) {
                    addNewRequestToList(data);
                }
            }
        } catch (e) {
            console.error('Error parsing WebSocket message:', e);
        }
    };
}

function statusBadge(data) {
    if (data.forward_ok === true) {
        return `<sl-badge variant="success" size="small" class="status-badge">${escapeHtml(String(data.status_code || 'Forwarded'))}</sl-badge>`;
    }
    if (data.forward_ok === false) {
        return `<sl-badge variant="danger" size="small" class="status-badge">${escapeHtml(String(data.status_code || 'Failed'))}</sl-badge>`;
    }
    return `<sl-badge variant="neutral" size="small" class="status-badge">Received</sl-badge>`;
}

function filterKey(data) {
    if (data.forward_ok === true) return 'ok';
    if (data.forward_ok === false) return 'failed';
    return 'received';
}

function addNewRequestToList(data) {
    const requestList = document.getElementById('request-list');
    const emptyState = requestList.querySelector('.empty-state');
    
    // Remove empty state if present
    if (emptyState) {
        emptyState.remove();
    }
    
    // Format timestamp - convert UTC to local time
    const timestamp = new Date(data.timestamp + (data.timestamp.endsWith('Z') ? '' : 'Z'));
    const timeStr = timestamp.toLocaleString(undefined, {
        month: 'short',
        day: 'numeric',
        hour: '2-digit',
        minute: '2-digit',
        second: '2-digit',
        hour12: false
    });
    
    // Create new request item (all dynamic text escaped via escapeHtml)
    const newItem = document.createElement('div');
    newItem.className = 'request-item';
    newItem.setAttribute('data-request-id', data.request_id);
    newItem.setAttribute('data-status', filterKey(data));
    if (data.timestamp) newItem.setAttribute('data-timestamp', data.timestamp);
    newItem.onclick = function() { showRequest(data.request_id); };

    const bodySize = data.body_length || '--';
    const method = escapeHtml(data.method || 'POST');

    newItem.innerHTML = `
        <div class="request-header">
            <sl-badge variant="primary" size="small">${method}</sl-badge>
            ${statusBadge(data)}
            <span class="request-time">${escapeHtml(timeStr)}</span>
        </div>
        <div class="request-path">/${escapeHtml(data.webhook_url || '')}</div>
        <div class="request-meta">
            <span class="meta-item">
                <sl-icon name="hdd"></sl-icon>
                ${escapeHtml(String(bodySize))} bytes
            </span>
            ${data.transform_error ? '<sl-badge variant="warning" size="small">transform error</sl-badge>' : ''}
            ${data.forward_ok === false ? `<sl-icon-button name="arrow-repeat" label="Resend" class="resend-request-btn" onclick="event.stopPropagation(); resendRequest(${Number(data.request_id)}, this)"></sl-icon-button>` : ''}
            <sl-icon-button name="trash" label="Delete" class="delete-request-btn" onclick="event.stopPropagation(); deleteRequest(${Number(data.request_id)})"></sl-icon-button>
        </div>
    `;
    
    // Insert at the top of the list
    requestList.insertBefore(newItem, requestList.firstChild);
    
    // Update request count in sidebar header
    const countSpan = document.querySelector('.sidebar-title span');
    if (countSpan) {
        const currentCount = parseInt(countSpan.textContent.match(/\d+/)?.[0] || '0');
        countSpan.textContent = `REQUESTS (${currentCount + 1})`;
    }
    
    // Update delete dialog count
    const deleteCount = document.getElementById('delete-count');
    if (deleteCount) {
        deleteCount.textContent = parseInt(deleteCount.textContent || '0') + 1;
    }
    
    // Flash animation
    newItem.style.backgroundColor = '#e0f2fe';
    setTimeout(() => {
        newItem.style.transition = 'background-color 0.5s';
        newItem.style.backgroundColor = '';
    }, 100);
}

// Initialize connection
connectWebSocket();

// Convert UTC timestamps to local time
function formatLocalDateTime(utcString) {
    const date = new Date(utcString);
    return date.toLocaleString(undefined, {
        month: 'short',
        day: 'numeric',
        hour: '2-digit',
        minute: '2-digit',
        second: '2-digit',
        hour12: false
    });
}

function formatLocalTime(utcString) {
    const date = new Date(utcString);
    return date.toLocaleTimeString(undefined, {
        hour: '2-digit',
        minute: '2-digit',
        second: '2-digit',
        hour12: false
    });
}

function convertTimestampsToLocal() {
    // Convert request-time elements (date + time)
    document.querySelectorAll('.request-time[data-utc]').forEach(el => {
        const utc = el.dataset.utc;
        if (utc) {
            el.textContent = formatLocalDateTime(utc);
        }
    });
    
    // Convert meta-time elements (time only)
    document.querySelectorAll('.meta-time[data-utc]').forEach(el => {
        const utc = el.dataset.utc;
        if (utc) {
            el.textContent = formatLocalTime(utc);
        }
    });
}

// Convert timestamps on page load
document.addEventListener('DOMContentLoaded', convertTimestampsToLocal);

// Load more requests
function loadMoreRequests() {
    const loadMoreBtn = document.getElementById('load-more-btn');
    if (!loadMoreBtn) return;
    
    const webhookUrl = loadMoreBtn.dataset.webhookUrl;
    const offset = parseInt(loadMoreBtn.dataset.offset) || 0;
    const total = parseInt(loadMoreBtn.dataset.total) || 0;
    
    loadMoreBtn.loading = true;
    
    fetch(`/api/webhook/${webhookUrl}/requests?offset=${offset}&limit=100`)
        .then(response => response.json())
        .then(data => {
            const requestList = document.getElementById('request-list');
            const loadMoreContainer = document.getElementById('load-more-container');
            
            // Add new request items before the load more button
            data.requests.forEach(req => {
                const newItem = document.createElement('div');
                newItem.className = 'request-item';
                newItem.setAttribute('data-request-id', req.id);
                newItem.setAttribute('data-status', filterKey(req));
                if (req.timestamp) newItem.setAttribute('data-timestamp', req.timestamp);
                newItem.onclick = function() { showRequest(req.id); };

                const dateTimeStr = req.timestamp ? formatLocalDateTime(req.timestamp) : 'Unknown';

                newItem.innerHTML = `
                    <div class="request-header">
                        <sl-badge variant="primary" size="small">${escapeHtml(req.method || 'POST')}</sl-badge>
                        ${statusBadge(req)}
                        <span class="request-time">${escapeHtml(dateTimeStr)}</span>
                    </div>
                    <div class="request-path">/${escapeHtml(webhookUrl)}</div>
                    <div class="request-meta">
                        <span class="meta-item">
                            <sl-icon name="hdd"></sl-icon>
                            ${escapeHtml(String(req.body_length))} bytes
                        </span>
                        ${req.transform_error ? '<sl-badge variant="warning" size="small">transform error</sl-badge>' : ''}
                        ${req.forward_ok === false ? `<sl-icon-button name="arrow-repeat" label="Resend" class="resend-request-btn" onclick="event.stopPropagation(); resendRequest(${Number(req.id)}, this)"></sl-icon-button>` : ''}
                        <sl-icon-button name="trash" label="Delete" class="delete-request-btn" onclick="event.stopPropagation(); deleteRequest(${Number(req.id)})"></sl-icon-button>
                    </div>
                `;

                requestList.insertBefore(newItem, loadMoreContainer);
            });
            
            // Update offset and remaining count
            const newOffset = offset + data.requests.length;
            const remaining = total - newOffset;
            
            if (data.has_more && remaining > 0) {
                loadMoreBtn.dataset.offset = newOffset;
                loadMoreBtn.innerHTML = `
                    <sl-icon slot="prefix" name="arrow-down-circle"></sl-icon>
                    Load More (${remaining} remaining)
                `;
            } else {
                // Remove load more button if no more requests
                loadMoreContainer.remove();
            }
            
            // Update sidebar count
            const countSpan = document.querySelector('.sidebar-title span');
            if (countSpan) {
                countSpan.textContent = `REQUESTS (${newOffset}/${total})`;
            }
        })
        .catch(error => {
            console.error('Error loading more requests:', error);
        })
        .finally(() => {
            loadMoreBtn.loading = false;
        });
}

// Initialize load more + resend buttons
document.addEventListener('DOMContentLoaded', function() {
    const loadMoreBtn = document.getElementById('load-more-btn');
    if (loadMoreBtn) {
        loadMoreBtn.addEventListener('click', loadMoreRequests);
    }

    const resendBtn = document.getElementById('resend-btn');
    if (resendBtn) {
        resendBtn.addEventListener('click', () => {
            if (currentRequestData && currentRequestData.id) {
                resendRequest(currentRequestData.id, resendBtn);
            }
        });
    }
});

// Show request details (AbortController: rapid clicks can't overwrite newer selections)
function showRequest(requestId) {
    // Remove active class from all items
    document.querySelectorAll('.request-item').forEach(item => {
        item.classList.remove('active');
    });

    // Add active class to clicked item
    const clickedItem = document.querySelector(`[data-request-id="${requestId}"]`);
    if (clickedItem) {
        clickedItem.classList.add('active');
    }

    if (requestAbort) requestAbort.abort();
    requestAbort = new AbortController();

    fetch(`/webhook/request/${requestId}`, { signal: requestAbort.signal })
        .then(response => response.json())
        .then(data => {
            currentRequestData = data;
            updateRequestDetails(data);
        })
        .catch(error => {
            if (error.name === 'AbortError') return;
            console.error('Error fetching request:', error);
        });
}

function updateRequestDetails(data) {
    // Update stats bar with the REAL recorded outcome (never faked)
    const statusEl = document.getElementById('status-code');
    if (data.forward_ok === true) {
        statusEl.textContent = data.status_code ? `${data.status_code} Forwarded` : 'Forwarded';
    } else if (data.forward_ok === false) {
        statusEl.textContent = data.status_code ? `${data.status_code} Failed` : 'Forward failed';
    } else {
        statusEl.textContent = 'Received';
    }
    
    // Only offer resend for deliveries that actually failed
    const resendBtn = document.getElementById('resend-btn');
    if (resendBtn) {
        resendBtn.style.display = data.forward_ok === false ? '' : 'none';
    }

    // Convert timestamp to local time
    let displayTimestamp = data.timestamp || 'N/A';
    if (data.timestamp) {
        const date = new Date(data.timestamp);
        displayTimestamp = date.toLocaleString(undefined, {
            month: 'short',
            day: 'numeric',
            year: 'numeric',
            hour: '2-digit',
            minute: '2-digit',
            second: '2-digit',
            hour12: false
        });
    }
    document.getElementById('timestamp').textContent = displayTimestamp;
    document.getElementById('response-time').textContent = data.response_ms != null ? `${data.response_ms}ms` : '--ms';
    document.getElementById('size').textContent = `${(data.body || '').length} bytes`;

    // Surface transform problems instead of silently showing the raw body
    const banner = document.getElementById('transform-error-banner');
    if (banner) {
        if (data.transform_error) {
            document.getElementById('transform-error-text').textContent =
                `Transform issue: ${data.transform_error} — showing original body.`;
            banner.style.display = '';
        } else {
            banner.style.display = 'none';
        }
    }
    
    // Update Body tab
    updateBodyTab(data.body);
    
    // Update Headers tab
    updateHeadersTab(data.headers);
    
    // Update Query Params tab
    updateQueryParamsTab(data.query_params);
}

function updateQueryParamsTab(queryParams) {
    const queryTable = document.getElementById('query-table');
    if (!queryTable) return;
    
    const tbody = queryTable.querySelector('tbody');
    const queryCount = document.getElementById('query-count');
    
    const params = queryParams || {};
    const paramEntries = Object.entries(params);
    
    if (queryCount) {
        queryCount.textContent = paramEntries.length;
    }
    
    tbody.innerHTML = '';
    
    if (paramEntries.length === 0) {
        tbody.innerHTML = '<tr><td colspan="2" class="empty-message">No query parameters</td></tr>';
        return;
    }
    
    paramEntries.forEach(([key, value]) => {
        const row = document.createElement('tr');
        row.innerHTML = `
            <td>${escapeHtml(key)}</td>
            <td>${escapeHtml(value)}</td>
        `;
        tbody.appendChild(row);
    });
}

function updateBodyTab(body) {
    const bodyContent = document.getElementById('body-content');
    const bodyContentText = document.getElementById('body-content-text');
    const codeElement = bodyContent.querySelector('code') || bodyContent;
    
    try {
        const parsed = JSON.parse(body);
        const formatted = JSON.stringify(parsed, null, 2);
        codeElement.textContent = formatted;
        if (bodyContentText) {
            bodyContentText.textContent = formatted;
        }
        
        // Apply syntax highlighting
        highlightJSON(codeElement);
    } catch (e) {
        codeElement.textContent = body;
        if (bodyContentText) {
            bodyContentText.textContent = body;
        }
    }
}

function updateHeadersTab(headers) {
    console.log('Updating headers tab:', headers);
    
    const headersTable = document.getElementById('headers-table');
    if (!headersTable) {
        console.error('Headers table not found');
        return;
    }
    
    const tbody = headersTable.querySelector('tbody');
    const headersCount = document.getElementById('headers-count');
    const headersContentText = document.getElementById('headers-content-text');
    
    tbody.innerHTML = '';
    
    const headerEntries = Object.entries(headers || {});
    if (headersCount) {
        headersCount.textContent = headerEntries.length;
    }
    
    // Update hidden text element for copy button
    if (headersContentText) {
        headersContentText.textContent = JSON.stringify(headers, null, 2);
    }
    
    if (headerEntries.length === 0) {
        tbody.innerHTML = '<tr><td colspan="2" class="empty-message">No headers</td></tr>';
        return;
    }
    
    headerEntries.forEach(([key, value]) => {
        const row = document.createElement('tr');
        row.innerHTML = `
            <td>${escapeHtml(key)}</td>
            <td>${escapeHtml(value)}</td>
        `;
        tbody.appendChild(row);
    });
    
    console.log('Headers table updated with', headerEntries.length, 'entries');
}

function highlightJSON(element) {
    // SEC-02: escape first, highlight second. Never innerHTML raw webhook content.
    // Operates on escaped text: quotes appear as &quot; — decode spans back after.
    const src = element.textContent;
    const parts = [];
    const token = (cls, text) => {
        parts.push(`<span class="${cls}">${escapeHtml(text)}</span>`);
        return `\u0000${parts.length - 1}\u0000`;
    };
    let code = src.replace(/("(?:[^"\\]|\\.)*")(\s*:)?/g, (m, str, colon) => {
        try {
            const val = JSON.parse(str);
            if (colon) return token('json-key', str) + colon;
            if (typeof val === 'string') return token('json-string', str);
            return escapeHtml(str);
        } catch {
            return escapeHtml(m);
        }
    });
    code = escapeHtml(code)
        .replace(/: (\u0000\d+\u0000|\d+\.?\d*)/g, ': <span class="json-number">$1</span>')
        .replace(/: (true|false)/g, ': <span class="json-boolean">$1</span>')
        .replace(/: (null)/g, ': <span class="json-null">$1</span>');
    code = code.replace(/\u0000(\d+)\u0000/g, (m, i) => parts[Number(i)] || m);
    element.innerHTML = code;
}

function escapeHtml(text) {
    const div = document.createElement('div');
    div.textContent = text == null ? '' : String(text);
    return div.innerHTML;
}

// Delete single request
function deleteRequest(requestId) {
    if (!confirm('Delete this request?')) return;
    
    fetch('/delete_request', {
        method: 'POST',
        headers: {
            'Content-Type': 'application/json'
        },
        body: JSON.stringify({ id: requestId })
    })
    .then(response => {
        if (response.ok) {
            const item = document.querySelector(`[data-request-id="${requestId}"]`);
            if (item) {
                item.remove();
                
                // Update counts
                const countSpan = document.querySelector('.sidebar-title span');
                if (countSpan) {
                    const currentCount = parseInt(countSpan.textContent.match(/\d+/)?.[0] || '1');
                    countSpan.textContent = `REQUESTS (${Math.max(0, currentCount - 1)})`;
                }
                const deleteCount = document.getElementById('delete-count');
                if (deleteCount) {
                    deleteCount.textContent = Math.max(0, parseInt(deleteCount.textContent || '1') - 1);
                }
            }
            
            // Clear details if this was the active request
            if (item && item.classList.contains('active')) {
                document.getElementById('body-content').innerHTML = '<code>Select a request to view details</code>';
            }
        }
    })
    .catch(error => {
        console.error('Error deleting request:', error);
    });
}

// Resend a stored request (re-queues it through the webhook's current settings)
function resendRequest(requestId, sourceBtn) {
    if (!requestId) return;

    const detailBtn = document.getElementById('resend-btn');
    const setBusy = (btn, busy) => {
        if (!btn) return;
        btn.disabled = busy;
        if ('loading' in btn) btn.loading = busy;
    };
    setBusy(sourceBtn, true);
    setBusy(detailBtn, true);

    const feedback = (html) => {
        if (!detailBtn) return;
        detailBtn.innerHTML = html;
        setTimeout(() => {
            detailBtn.innerHTML = '<sl-icon slot="prefix" name="arrow-repeat"></sl-icon>Resend';
            setBusy(detailBtn, false);
        }, 2000);
    };

    fetch(`/resend/${Number(requestId)}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: '{}'
    })
    .then(async response => {
        const data = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(data.detail || `HTTP ${response.status}`);
        feedback('<sl-icon slot="prefix" name="check-circle"></sl-icon>Queued');
    })
    .catch(error => {
        console.error('Error resending request:', error);
        feedback('<sl-icon slot="prefix" name="exclamation-circle"></sl-icon>Failed');
    })
    .finally(() => setBusy(sourceBtn, false));
}

// Filter functionality
const statusFilter = document.getElementById('status-filter');
const dateFilter = document.getElementById('date-filter');

function applyFilters() {
    const statusValue = statusFilter?.value;
    const dateValue = dateFilter?.value;
    const items = document.querySelectorAll('.request-item');
    
    console.log('Applying filters - Status:', statusValue, 'Date:', dateValue);
    
    items.forEach(item => {
        let showItem = true;

        // Forwarding-outcome filter (values: ok | failed | received)
        if (statusValue) {
            const itemStatus = item.getAttribute('data-status');
            if (itemStatus !== statusValue) {
                showItem = false;
            }
        }

        // Date filter — uses the ISO timestamp in data-timestamp (falls back to visible text)
        if (dateValue && showItem) {
            const iso = item.getAttribute('data-timestamp');
            const now = new Date();
            const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate());

            const ts = iso ? new Date(iso) : null;
            if (ts && !isNaN(ts)) {
                switch (dateValue) {
                    case 'today':
                        if (ts < startOfToday) showItem = false;
                        break;
                    case 'yesterday': {
                        const startOfYesterday = new Date(startOfToday);
                        startOfYesterday.setDate(startOfYesterday.getDate() - 1);
                        if (ts < startOfYesterday || ts >= startOfToday) showItem = false;
                        break;
                    }
                    case 'week':
                        if (ts < startOfToday.getTime() - 7 * 864e5) showItem = false;
                        break;
                    case 'month':
                        if (ts < startOfToday.getTime() - 30 * 864e5) showItem = false;
                        break;
                }
            }
        }

        item.style.display = showItem ? '' : 'none';
    });
}

if (statusFilter) {
    statusFilter.addEventListener('sl-change', applyFilters);

    statusFilter.addEventListener('sl-clear', applyFilters);
}

if (dateFilter) {
    dateFilter.addEventListener('sl-change', applyFilters);

    dateFilter.addEventListener('sl-clear', applyFilters);
}

// Delete all functionality
document.addEventListener('DOMContentLoaded', function() {
    const deleteAllBtn = document.querySelector('.delete-all-btn');
    const deleteAllDialog = document.querySelector('.delete-all-dialog');
    const cancelBtn = document.querySelector('.dialog-cancel-btn');
    const confirmBtn = document.querySelector('.dialog-confirm-btn');
    
    if (deleteAllBtn) {
        deleteAllBtn.addEventListener('click', () => {
            deleteAllDialog.show();
        });
    }
    
    if (cancelBtn) {
        cancelBtn.addEventListener('click', () => {
            deleteAllDialog.hide();
        });
    }
    
    if (confirmBtn) {
        confirmBtn.addEventListener('click', () => {
            const path = window.location.pathname;
            const pathParts = path.split('/');
            const webhookId = pathParts[pathParts.length - 1];
            
            fetch('/webhooks/delete_all', {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json'
                },
                body: JSON.stringify({ webhook_id: webhookId })
            })
            .then(response => response.json())
            .then(data => {
                if (data.message) {
                    location.reload();
                }
            })
            .catch(error => {
                console.error('Error deleting all requests:', error);
            })
            .finally(() => {
                deleteAllDialog.hide();
            });
        });
    }
    
    // Copy cURL button - now copies selected request's data
    const copyCurlBtn = document.getElementById('copy-curl-btn');
    if (copyCurlBtn) {
        copyCurlBtn.addEventListener('click', () => {
            let url = window.location.origin + '/' + document.querySelector('.endpoint-url').textContent.replace('/', '');
            
            if (!currentRequestData) {
                // No request selected - generate sample curl
                const curl = `curl -X POST "${url}" -H "Content-Type: application/json" -d '{"test": "data"}'`;
                navigator.clipboard.writeText(curl).then(() => {
                    copyCurlBtn.innerHTML = '<sl-icon slot="prefix" name="check"></sl-icon>Copied!';
                    setTimeout(() => {
                        copyCurlBtn.innerHTML = '<sl-icon slot="prefix" name="terminal"></sl-icon>Copy cURL';
                    }, 2000);
                });
                return;
            }
            
            // Add query params to URL
            if (currentRequestData.query_params && Object.keys(currentRequestData.query_params).length > 0) {
                const params = new URLSearchParams(currentRequestData.query_params).toString();
                url += '?' + params;
            }
            
            // Build curl with actual headers and body
            let curl = `curl -X POST "${url}"`;
            
            // Add headers
            if (currentRequestData.headers) {
                Object.entries(currentRequestData.headers).forEach(([key, value]) => {
                    // Skip some internal headers
                    if (!['host', 'content-length', 'accept-encoding'].includes(key.toLowerCase())) {
                        curl += ` \\\n  -H "${key}: ${value}"`;
                    }
                });
            }
            
            // Add body
            if (currentRequestData.body) {
                const escapedBody = currentRequestData.body.replace(/'/g, "'\\''");
                curl += ` \\\n  -d '${escapedBody}'`;
            }
            
            navigator.clipboard.writeText(curl).then(() => {
                copyCurlBtn.innerHTML = '<sl-icon slot="prefix" name="check"></sl-icon>Copied!';
                setTimeout(() => {
                    copyCurlBtn.innerHTML = '<sl-icon slot="prefix" name="terminal"></sl-icon>Copy cURL';
                }, 2000);
            });
        });
    }
    
    // Format buttons
    const formatJsonBtn = document.getElementById('format-json');
    const formatRawBtn = document.getElementById('format-raw');
    
    if (formatJsonBtn && formatRawBtn) {
        formatJsonBtn.addEventListener('click', () => {
            if (currentRequestData) {
                const bodyContent = document.getElementById('body-content');
                const bodyContentText = document.getElementById('body-content-text');
                const codeElement = bodyContent.querySelector('code') || bodyContent;
                
                try {
                    const parsed = JSON.parse(currentRequestData.body);
                    const formatted = JSON.stringify(parsed, null, 2);
                    codeElement.textContent = formatted;
                    if (bodyContentText) {
                        bodyContentText.textContent = formatted;
                    }
                    highlightJSON(codeElement);
                } catch (e) {
                    console.error('Failed to format JSON:', e);
                }
            }
        });
        
        formatRawBtn.addEventListener('click', () => {
            if (currentRequestData) {
                const bodyContent = document.getElementById('body-content');
                const bodyContentText = document.getElementById('body-content-text');
                const codeElement = bodyContent.querySelector('code') || bodyContent;
                codeElement.textContent = currentRequestData.body;
                if (bodyContentText) {
                    bodyContentText.textContent = currentRequestData.body;
                }
            }
        });
    }
});
