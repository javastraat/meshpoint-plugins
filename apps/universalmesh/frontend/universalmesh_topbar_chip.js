/**
 * Topbar chip: is the UniversalMesh gateway there, and how many Wijks does it
 * know. Same look as the built-in chips (.topbar-serial classes). Hidden while
 * no gateway is set up.
 */
(function () {
    'use strict';

    class UniversalMeshTopbarChip {
        mount(rootEl) {
            this._el = rootEl;
            this._el.hidden = true;
        }

        init() {
            this._refresh();
            this._timer = setInterval(() => this._refresh(), 15_000);
        }

        destroy() {
            clearInterval(this._timer);
        }

        async _refresh() {
            try {
                const res = await fetch('/api/universalmesh/summary', { credentials: 'same-origin' });
                if (res.ok) this._paint(await res.json());
            } catch (_e) { /* keep the last one */ }
        }

        _paint(data) {
            this._el.hidden = !data.configured;
            this._el.textContent = '';
            if (!data.configured) return;
            const online = data.online > 0;
            const wijks = `${data.wijks} ${data.wijks === 1 ? 'Wijk' : 'Wijks'}`;
            const who = data.configured === 1 ? (data.name || 'gateway') : `${data.online}/${data.configured}`;

            const root = document.createElement('a');
            root.className = `topbar-serial${online ? '' : ' topbar-serial--offline'}`;
            root.href = '#/universalmesh';
            root.title = 'UniversalMesh gateway';
            root.setAttribute('aria-label',
                `UniversalMesh ${who} ${online ? `online, ${wijks}` : 'offline'} -- go to UniversalMesh page`);

            const span = (name, text) => {
                const el = document.createElement('span');
                el.className = `topbar-serial__${name}`;
                if (text) el.textContent = text;
                return el;
            };
            const lamp = span('lamp');
            lamp.classList.add(`topbar-serial__lamp--${online ? 'online' : 'offline'}`);
            lamp.appendChild(span('dot'));
            root.append(span('brand', 'UM'), lamp, span('call', who), span('sep', '·'),
                span('freq', online ? wijks : 'offline'));
            this._el.appendChild(root);
        }
    }

    window.registerTopbarChip({ id: 'universalmesh', make: () => new UniversalMeshTopbarChip() });
}());
