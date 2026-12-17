// Main map page: shows today's map with a list (in the side panel) of every
// historical map or volume of map sheets, like a year of Sanborn maps. Maps that
// cover the area on screen are listed first; the rest are under "Other places".
// Both lists are grouped by decade and can be filtered. Picking one draws it (each sheet rotated into place using its saved
// corners) over today's map. Also an opacity slider and a "Show my
// location" button that puts a blue dot where the visitor is.
(function () {
    "use strict";

    // === DATA FROM THE PAGE ===
    const data = JSON.parse(document.getElementById("viewer-data").textContent);
    const msg = data.messages;
    const buttonsEl = document.getElementById("map-buttons");
    const emptyEl = document.getElementById("map-buttons-empty");
    const opacityInput = document.getElementById("map-opacity");
    const locateButton = document.getElementById("locate-me");
    const statusEl = document.getElementById("viewer-status");
    const filterInput = document.getElementById("map-filter");  // missing when there are no maps

    // === BASE MAP ===
    const map = L.map("viewer-map");
    window.addBasemap(map, { labels: msg.basemaps });

    // Fallback view when there are no maps at all: downtown Harrisonburg
    const DEFAULT_VIEW = [38.4496, -78.8689];

    // === HISTORICAL OVERLAY ===
    // Each entry in data.maps is one button: { key, title, year, credit, sheets }.
    // A standalone map has one sheet; a volume has many.
    let overlay = null;   // a layer group holding one rotated image per sheet
    let activeKey = null; // key of the entry currently drawn, or null
    let activeCredit = "";

    // The three corners the rotated-image plugin needs, from a sheet's saved data
    function cornersOf(sheet) {
        return [sheet.corners.topleft, sheet.corners.topright, sheet.corners.bottomleft];
    }

    // The area a sheet covers: its 3 saved corners plus the 4th (bottom-right),
    // which sits opposite the top-left corner
    function sheetBounds(sheet) {
        const c = sheet.corners;
        const bottomright = [
            c.topright[0] + c.bottomleft[0] - c.topleft[0],
            c.topright[1] + c.bottomleft[1] - c.topleft[1],
        ];
        return L.latLngBounds([c.topleft, c.topright, c.bottomleft, bottomright]);
    }

    // The area an entry covers: all of its sheets together
    function boundsOf(m) {
        const all = L.latLngBounds([]);
        m.sheets.forEach(function (sheet) { all.extend(sheetBounds(sheet)); });
        return all;
    }

    // The credit text goes into Leaflet's attribution box, which reads HTML, so escape it
    function escapeHtml(text) {
        const div = document.createElement("div");
        div.textContent = text;
        return div.innerHTML;
    }

    // Shows the entry's required credit (and removes the previous one)
    function setCredit(credit) {
        if (activeCredit) map.attributionControl.removeAttribution(activeCredit);
        activeCredit = credit ? escapeHtml(credit) : "";
        if (activeCredit) map.attributionControl.addAttribution(activeCredit);
    }

    // Zooms out far enough to see every map (or to the fallback spot if none)
    function showAllMaps() {
        if (data.maps.length) {
            const all = L.latLngBounds([]);
            data.maps.forEach(function (m) { all.extend(boundsOf(m)); });
            map.fitBounds(all, { padding: [20, 20] });
        } else {
            map.setView(DEFAULT_VIEW, 14);
        }
    }

    // Starting view when nothing is picked: the town with the most maps, so its
    // maps are "on this part of the map" and other towns are listed under
    // "Other places" (picking one flies there). Maps are grouped into towns by
    // their centers (within about 20 km), and maps wider than a town (like a
    // county survey) are left out when zooming so the view stays at street level.
    const TOWN_KM = 20;
    const CITY_SCALE_KM = 15;

    function homeView() {
        if (!data.maps.length) { showAllMaps(); return; }
        const towns = [];
        data.maps.forEach(function (m) {
            const b = boundsOf(m);
            const center = b.getCenter();
            const town = towns.find(function (t) { return t.center.distanceTo(center) < TOWN_KM * 1000; });
            const item = { bounds: b, wide: b.getNorthWest().distanceTo(b.getSouthEast()) > CITY_SCALE_KM * 1000 };
            if (town) town.items.push(item); else towns.push({ center: center, items: [item] });
        });
        towns.sort(function (a, b) { return b.items.length - a.items.length; });
        const local = towns[0].items.filter(function (i) { return !i.wide; });
        const view = L.latLngBounds([]);
        (local.length ? local : towns[0].items).forEach(function (i) { view.extend(i.bounds); });
        map.fitBounds(view, { padding: [20, 20] });
    }

    // Hides the historical map and drops ?map= from the address bar
    function hideMap() {
        if (overlay) map.removeLayer(overlay);
        overlay = null;
        activeKey = null;
        setCredit("");
        history.replaceState(null, "", location.pathname);
        renderButtons();
    }

    // Shows the map or volume with this key ("map-3", "volume-2") and zooms to it
    function showMap(key) {
        const m = data.maps.find(function (item) { return item.key === key; });
        if (!m) return;
        if (overlay) map.removeLayer(overlay);
        activeKey = key;
        const opacity = Number(opacityInput.value);
        overlay = L.layerGroup(m.sheets.map(function (sheet) {
            return L.imageOverlay.rotated(sheet.imageUrl, ...cornersOf(sheet), { opacity: opacity });
        })).addTo(map);
        setCredit(m.credit);
        map.fitBounds(boundsOf(m), { padding: [20, 20] });
        // Keep ?map=<id> or ?volume=<id> in the address bar so the view can be shared
        const [kind, id] = key.split("-");
        history.replaceState(null, "", "?" + kind + "=" + id);
        renderButtons();
    }

    // === MAP LIST ===
    // The side panel lists every map as a button, in two sections: maps that
    // overlap the view, then "Other places" (collapsed). Each section is grouped
    // by decade. The filter box narrows both by title or year.
    let othersOpen = false;  // remembers whether "Other places" was left open

    // Does this entry match what's typed in the filter box?
    function matchesFilter(m) {
        const text = filterInput ? filterInput.value.trim().toLowerCase() : "";
        return !text || (m.year + " " + m.title).toLowerCase().includes(text);
    }

    // One row: the year, the title, and how many sheets it has
    function choiceButton(m) {
        const button = document.createElement("button");
        button.type = "button";
        button.className = "map-choice";
        button.dataset.key = m.key;
        // aria-pressed tells screen readers which map is on
        button.setAttribute("aria-pressed", String(m.key === activeKey));

        const year = document.createElement("span");
        year.className = "map-choice-year";
        year.textContent = m.year;
        const title = document.createElement("span");
        title.className = "map-choice-title";
        title.textContent = m.title;
        const meta = document.createElement("span");
        meta.className = "map-choice-meta";
        meta.textContent = m.sheets.length > 1
            ? msg.sheets.replace("%s", m.sheets.length)
            : msg.single;
        button.append(year, title, meta);

        button.addEventListener("click", function () {
            // Clicking the map that's already on turns it off
            if (m.key === activeKey) hideMap(); else showMap(m.key);
        });
        return button;
    }

    // A list of entries grouped under decade headings ("1870s", "1900s", ...)
    function decadeGroups(list) {
        const wrap = document.createElement("div");
        let current = null;
        let group = null;
        list.forEach(function (m) {
            const decade = Math.floor(m.year / 10) * 10;
            if (decade !== current) {
                current = decade;
                const heading = document.createElement("h4");
                heading.className = "map-decade";
                heading.textContent = msg.decade.replace("%s", decade);
                group = document.createElement("div");
                group.className = "map-decade-list";
                wrap.append(heading, group);
            }
            group.appendChild(choiceButton(m));
        });
        return wrap;
    }

    // Rebuilds the list (after moving the map, filtering, or switching maps).
    // The shown map always counts as "here" so it can be switched off.
    function renderButtons() {
        const view = map.getBounds();
        const shown = data.maps.filter(matchesFilter);
        const here = shown.filter(function (m) {
            return m.key === activeKey || boundsOf(m).intersects(view);
        });
        const elsewhere = shown.filter(function (m) { return here.indexOf(m) === -1; });

        // Rebuilding the list would drop keyboard focus: note which row had it
        const focused = buttonsEl.contains(document.activeElement)
            ? document.activeElement.dataset.key : null;

        buttonsEl.replaceChildren();
        if (here.length) {
            const heading = document.createElement("h3");
            heading.className = "map-section-label";
            heading.textContent = msg.inView;
            buttonsEl.append(heading, decadeGroups(here));
        }
        if (elsewhere.length) {
            const details = document.createElement("details");
            details.className = "map-elsewhere";
            // Open it when nothing is here, or if the visitor left it open
            details.open = othersOpen || !here.length;
            details.addEventListener("toggle", function () { othersOpen = details.open; });
            const summary = document.createElement("summary");
            summary.className = "map-section-label";
            summary.textContent = msg.elsewhere + " (" + elsewhere.length + ")";
            details.append(summary, decadeGroups(elsewhere));
            buttonsEl.appendChild(details);
        }
        if (focused) {
            const again = buttonsEl.querySelector('[data-key="' + focused + '"]');
            if (again) again.focus({ preventScroll: true });
        }

        // No maps at all: keep the page's own "none aligned yet" message
        if (!data.maps.length) return;

        // Say why the list is empty or short
        emptyEl.replaceChildren();
        if (!shown.length) {
            emptyEl.textContent = msg.noMatch;
        } else if (!here.length) {
            emptyEl.append(msg.noneHere + " ");
            const back = document.createElement("button");
            back.type = "button";
            back.className = "link-button";
            back.textContent = msg.showAll;
            back.addEventListener("click", showAllMaps);
            emptyEl.appendChild(back);
        }
    }

    if (filterInput) filterInput.addEventListener("input", renderButtons);

    // Panning, zooming, and the GPS re-center all end in "moveend"
    map.on("moveend", renderButtons);

    // Opacity slider
    opacityInput.addEventListener("input", function () {
        if (!overlay) return;
        const opacity = Number(opacityInput.value);
        overlay.eachLayer(function (layer) { layer.setOpacity(opacity); });
    });

    // === YOUR LOCATION ===
    // Browsers only allow this on https:// or localhost, and only after the visitor agrees
    let dot = null;
    let accuracyRing = null;
    let firstFix = true;

    locateButton.addEventListener("click", function () {
        statusEl.textContent = msg.locating;
        firstFix = true;
        // watch: keep updating as the visitor walks around
        map.locate({ watch: true, enableHighAccuracy: true });
    });

    // Each new position: move the dot (and center on it the first time only, so
    // the map doesn't keep jumping back while the visitor pans around)
    map.on("locationfound", function (e) {
        if (!dot) {
            accuracyRing = L.circle(e.latlng, { radius: e.accuracy, color: "#1a73e8", weight: 1, fillOpacity: 0.1 }).addTo(map);
            dot = L.circleMarker(e.latlng, { radius: 8, color: "#ffffff", weight: 3, fillColor: "#1a73e8", fillOpacity: 1 }).addTo(map);
        } else {
            dot.setLatLng(e.latlng);
            accuracyRing.setLatLng(e.latlng).setRadius(e.accuracy);
        }
        if (firstFix) {
            map.setView(e.latlng, Math.max(map.getZoom(), 16));
            firstFix = false;
        }
        statusEl.textContent = msg.located.replace("%s", Math.round(e.accuracy));
    });

    // Permission denied, no GPS, or not on https
    map.on("locationerror", function (e) {
        statusEl.textContent = msg.locateError + " " + e.message;
    });

    // === START ===
    // A ?map=<id> or ?volume=<id> link opens it; otherwise start on the main town
    if (data.selected !== null) showMap(data.selected); else homeView();
})();
