/* SoundWave admin: remembers table density (comfortable / compact) per browser.
   Pure progressive enhancement: with storage blocked or JS off the tables just stay comfortable. */
(function () {
    'use strict';
    var KEY = 'sw-admin-density';
    var root = document.documentElement;

    function read() { try { return window.localStorage.getItem(KEY); } catch (e) { return null; } }
    function write(v) { try { window.localStorage.setItem(KEY, v); } catch (e) { /* storage blocked */ } }
    function apply(compact) { root.classList.toggle('sw-compact', compact); }

    apply(read() === 'compact');            // set early so the table does not jump

    document.addEventListener('DOMContentLoaded', function () {
        var table = document.getElementById('result_list');
        if (!table) return;                  // only on changelists

        var host = document.querySelector('#changelist .actions') ||
                   document.querySelector('#changelist-search') ||
                   table.closest('.card');
        if (!host) return;

        var btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'btn btn-sm btn-outline-secondary sw-density-toggle';
        function label() {
            var compact = root.classList.contains('sw-compact');
            btn.setAttribute('aria-pressed', compact ? 'true' : 'false');
            btn.innerHTML = '<i class="fas fa-' + (compact ? 'expand-alt' : 'compress-alt') + '"></i> ' +
                            (compact ? 'Comfortable rows' : 'Compact rows');
        }
        btn.addEventListener('click', function () {
            var compact = !root.classList.contains('sw-compact');
            apply(compact);
            write(compact ? 'compact' : 'comfortable');
            label();
        });
        label();
        host.appendChild(btn);
    });
}());
