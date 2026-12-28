/**
 * UniversalMesh page, Graphs tab: battery and signal of one Wijk over time.
 *
 * It has its own DOM that the page's refresh leaves alone, so a graph doesn't
 * flicker or lose its tooltip. Chart.js comes from core, loaded when needed.
 * The backend gives ages, so only the time zone of the browser matters.
 */
(function () {
    'use strict';

    const RANGES = [[24, '24 hours'], [168, '7 days'], [720, '30 days'], [2160, '90 days']];
    const RANGE_KEY = 'meshpoint.universalmeshGraphHours';
    const RELOAD_MS = 60_000;
    const MAX_LINES = 8;           // as many as there are colours that can be told apart
    const MAX_ROWS = 200;
    const MIN_GAP_MS = 3_600_000;

    const clock = (ms) => new Date(ms).toLocaleString([], {
        day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit', hour12: false });

    /** Points with an empty one in every long silence, so that the line stops there. */
    function withGaps(points) {
        const steps = points.slice(1).map((p, i) => p.x - points[i].x).sort((a, b) => a - b);
        const limit = Math.max(MIN_GAP_MS, 4 * (steps[Math.floor(steps.length / 2)] || 0));
        return points.flatMap((p, i) => (i && p.x - points[i - 1].x > limit ? [{ x: p.x - 1, y: null }, p] : [p]));
    }

    /** Whole hours or days, in the time zone of the browser. */
    function timeTicks(now, hours) {
        const step = { 24: 4, 168: 1, 720: 5, 2160: 15 }[hours];     // hours for one day, else days
        const at = new Date(now);
        if (hours <= 24) at.setHours(at.getHours() - at.getHours() % step, 0, 0, 0);
        else at.setHours(0, 0, 0, 0);
        const ticks = [];
        while (at.getTime() >= now - hours * 3_600_000) {
            ticks.unshift({ value: at.getTime() });
            if (hours <= 24) at.setHours(at.getHours() - step);
            else at.setDate(at.getDate() - step);
        }
        return ticks;
    }

    const crosshair = {
        id: 'umCrosshair',
        beforeDatasetsDraw(chart) {
            const active = chart.tooltip?.getActiveElements?.()[0];
            if (!active) return;
            const { ctx, chartArea } = chart;
            ctx.save();
            ctx.strokeStyle = chart.options.umInk;
            ctx.lineWidth = 1;
            ctx.beginPath();
            ctx.moveTo(active.element.x, chartArea.top);
            ctx.lineTo(active.element.x, chartArea.bottom);
            ctx.stroke();
            ctx.restore();
        },
    };

    class Graphs {
        /** kit: api, esc, dbm from the page. */
        constructor(el, kit) {
            this._el = el;
            this._kit = kit;
            this._mac = '';
            this._wijks = [];
            this._charts = {};
            this._history = null;
            this._loadedAt = 0;
            this._request = 0;
            let hours = 0;
            try { hours = Number(localStorage.getItem(RANGE_KEY)); } catch (_e) { /* private mode */ }
            this._hours = RANGES.some(([h]) => h === hours) ? hours : 24;
            const panel = (id, title) => `<section class="lw-section"><div class="panel">
                <div class="panel__header um-card__head"><span class="um-card__name">${title}</span><span class="um-card__ask um-muted" data-um-now="${id}"></span></div>
                <div class="um-card__body"><p class="um-muted" data-um-none="${id}" hidden></p>
                    <div class="um-chart" data-um-box="${id}"><canvas data-um-chart="${id}" role="img" aria-label="${title} over time"></canvas></div></div>
            </div></section>`;
            el.innerHTML = `<div class="um-graph-bar">
                    <select class="cfg-field__input" data-um-graph-wijk aria-label="Wijk"></select>
                    <span class="lw-tabs" role="group" aria-label="Period">${RANGES.map(([h, label]) =>
        `<button class="lw-tab" type="button" data-um-hours="${h}">${label}</button>`).join('')}</span>
                </div>
                <p class="um-error" data-um-graph-error role="status" hidden></p>
                <div data-um-graphs>${panel('battery', 'Battery')}${panel('signal', 'Signal at the gateway')}
                <details class="um-raw"><summary>Show the numbers</summary><div class="panel lw-table-wrap um-numbers" data-um-numbers></div></details></div>`;
            this._q('[data-um-graph-wijk]').addEventListener('change', (e) => this.select(e.target.value));
            el.addEventListener('click', (e) => {
                const button = e.target.closest('[data-um-hours]');
                if (button) this._setHours(Number(button.dataset.umHours));
            });
            window.addEventListener('meshpoint:themechange', () => this._draw());
            this._markRange();
        }

        _q(selector) { return this._el.querySelector(selector); }

        /** New data of the page: keep the list of Wijks, and the graphs now and then. */
        update(data) {
            const { esc } = this._kit;
            this._wijks = data.wijks;
            const select = this._q('[data-um-graph-wijk]');
            const options = data.wijks.map((w) => `<option value="${esc(w.mac)}">${esc(w.name || w.mac)}</option>`).join('');
            if (options !== this._options) {
                this._options = options;
                select.innerHTML = options;
            }
            if (!data.wijks.some((w) => w.mac === this._mac)) this._mac = data.wijks[0]?.mac || '';
            select.value = this._mac;
            select.disabled = !this._mac;
            if (Date.now() - this._loadedAt >= RELOAD_MS) this._load();
        }

        select(mac) {
            this._mac = mac;
            this._q('[data-um-graph-wijk]').value = mac;
            this._load();
        }

        _setHours(hours) {
            this._hours = hours;
            try { localStorage.setItem(RANGE_KEY, String(hours)); } catch (_e) { /* private mode */ }
            this._markRange();
            this._load();
        }

        _markRange() {
            this._el.querySelectorAll('[data-um-hours]').forEach((b) => {
                const active = Number(b.dataset.umHours) === this._hours;
                b.classList.toggle('lw-tab--active', active);
                b.setAttribute('aria-pressed', String(active));
            });
        }

        async _load() {
            const request = ++this._request;
            const box = this._q('[data-um-graphs]');
            let error = '';
            this._loadedAt = Date.now();
            box.classList.add('um-loading');
            try {
                if (this._mac) {
                    const found = await this._kit.api(`/history?mac=${encodeURIComponent(this._mac)}&hours=${this._hours}`);
                    if (!window.Chart) await window.MeshpointVendor.ensure('chart');
                    if (request !== this._request) return;       // another Wijk or period was chosen meanwhile
                    this._setHistory(found);
                } else this._setHistory({ battery: { points: [] }, signal: [] });
            } catch (err) {
                if (request !== this._request) return;
                error = `Can't read the history: ${err.message}`;
            }
            box.classList.remove('um-loading');
            const line = this._q('[data-um-graph-error]');
            line.textContent = error;
            line.hidden = !error;
        }

        _setHistory(found) {
            const now = Date.now();
            const at = (p) => now - p.age_sec * 1000;
            this._history = {
                now, hours: this._hours,
                battery: found.battery.points.length ? [{ ...found.battery, label: 'Battery',
                    points: found.battery.points.map((p) => ({ x: at(p), y: p.percent, mv: p.mv })) }] : [],
                signal: found.signal.slice(0, MAX_LINES).map((s) => ({ ...s, label: s.gateway,
                    points: s.points.map((p) => ({ x: at(p), y: p.rssi })) })),
            };
            this._draw();
        }

        _draw() {
            if (!this._history || !window.Chart) return;
            const { esc, dbm } = this._kit;
            const { battery, signal } = this._history;
            const volt = (p) => (p.mv ? ` (${(p.mv / 1000).toFixed(2)} V)` : '');
            const percent = (p) => `${p.y}%${volt(p)}`;
            const signalText = (p) => dbm(p.y);
            this._chart('battery', battery, percent, { min: 0, max: 100, unit: '%' },
                'No battery values in this period. One is saved with every status page of a repeater: by itself every hour or slower (see Settings), or with "Ask now".');
            this._chart('signal', signal, signalText, { unit: ' dBm' },
                'No signal values in this period. One is saved every 10 minutes, while a gateway hears this Wijk directly.');

            this._q('[data-um-now="battery"]').textContent = battery.map((b) =>
                `Last ${percent({ y: b.last.percent, mv: b.last.mv })}, lowest ${b.lowest}%`).join('');
            this._q('[data-um-now="signal"]').textContent = signal.map((s) =>
                `${signal.length > 1 ? `${s.label}: l` : 'L'}ast ${dbm(s.last)}, weakest ${dbm(s.lowest)}`).join(' · ');

            const rows = [...battery.map((s) => [s, 'Battery', percent]), ...signal.map((s) => [s, `Signal at ${s.label}`, signalText])]
                .flatMap(([s, what, text]) => s.points.map((p) => [p.x, what, text(p)])).sort((a, b) => b[0] - a[0]);
            this._q('[data-um-numbers]').innerHTML = `<table class="lw-table"><thead><tr><th>Time</th><th>What</th><th>Value</th></tr></thead>
                <tbody>${rows.slice(0, MAX_ROWS).map(([x, what, value]) => `<tr><td>${esc(clock(x))}</td><td>${esc(what)}</td><td>${esc(value)}</td></tr>`).join('')}</tbody></table>
                <p class="um-muted">${[rows.length > MAX_ROWS && `The newest ${MAX_ROWS} of ${rows.length}.`,
        this._history.hours > 24 && 'In a period of more than a day, values close together are averaged, here and in the graphs.'].filter(Boolean).join(' ')}</p>`;
        }

        _chart(id, series, text, axis, none) {
            const empty = !series.length;
            const note = this._q(`[data-um-none="${id}"]`);
            note.textContent = none;
            note.hidden = !empty;
            this._q(`[data-um-box="${id}"]`).hidden = empty;
            this._charts[id]?.destroy();
            this._charts[id] = null;
            if (empty) return;
            const css = getComputedStyle(this._el);
            const ink = window.ChartTheme?.ink() || { fg: '#94a3b8', faint: '#94a3b8', grid: 'rgba(148,163,184,0.18)' };
            const { now, hours } = this._history;
            const values = series.flatMap((s) => s.points.map((p) => p.y));
            this._charts[id] = new window.Chart(this._q(`[data-um-chart="${id}"]`), {
                type: 'line',
                plugins: [crosshair],
                data: { datasets: series.map((s, i) => {
                    const colour = css.getPropertyValue(`--um-line-${i + 1}`).trim();
                    return { label: s.label, data: withGaps(s.points), borderColor: colour, backgroundColor: colour, borderWidth: 2,
                        pointRadius: s.points.length <= 60 ? 3 : 1, pointHoverRadius: 5, pointHitRadius: 12,
                        clip: 8 };       // px past the edge, so that a dot on it is drawn whole
                }) },
                options: {
                    umInk: ink.faint,
                    responsive: true, maintainAspectRatio: false, animation: false,
                    interaction: { mode: 'nearest', axis: 'x', intersect: false },
                    plugins: {
                        legend: { display: series.length > 1, position: 'bottom', labels: { color: ink.fg, boxWidth: 14, boxHeight: 2 } },
                        tooltip: { caretPadding: 8, displayColors: series.length > 1, callbacks: {
                            title: (items) => (items.length ? clock(items[0].parsed.x) : ''),
                            label: (item) => (series.length > 1 ? `${text(item.raw)}  ${item.dataset.label}` : text(item.raw)),
                        } },
                    },
                    scales: {
                        x: { type: 'linear', min: now - hours * 3_600_000, max: now, grid: { display: false },
                            afterBuildTicks: (scale) => { scale.ticks = timeTicks(now, hours); },
                            ticks: { color: ink.fg, maxRotation: 0, callback: (v) => (hours <= 24
                                ? new Date(v).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', hour12: false })
                                : new Date(v).toLocaleDateString([], { day: 'numeric', month: 'short' })) } },
                        y: { min: axis.min, max: axis.max, suggestedMin: Math.min(...values) - 5, suggestedMax: Math.max(...values) + 5,
                            grid: { color: ink.grid }, ticks: { color: ink.fg, maxTicksLimit: 6, callback: (v) => `${v}${axis.unit}` } },
                    },
                },
            });
        }
    }

    window.universalMeshViews = { ...window.universalMeshViews, Graphs };
}());
