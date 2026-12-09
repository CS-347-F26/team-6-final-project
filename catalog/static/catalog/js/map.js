// Main map page: shows today's map with a button for every historical map (or
// volume of map sheets, like a year of Sanborn maps) that covers the area on
// screen. Picking one draws it (each sheet rotated into place using its saved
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

    // === BASE MAP ===
    const map = L.map("viewer-map");
    window.addBasemap(map);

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

    // === MAP BUTTONS ===
    // Rebuilds the button row: one button per map that overlaps the view.
    // The shown map always keeps its button so it can be switched off.
    function renderButtons() {
        const view = map.getBounds();
        const here = data.maps.filter(function (m) {
            return m.key === activeKey || boundsOf(m).intersects(view);
        });
        buttonsEl.replaceChildren();
        here.forEach(function (m) {
            const button = document.createElement("button");
            button.type = "button";
            button.className = "map-choice";
            button.textContent = m.year + " · " + m.title;
            // aria-pressed tells screen readers which map is on
            button.setAttribute("aria-pressed", String(m.key === activeKey));
            button.addEventListener("click", function () {
                // Clicking the map that's already on turns it off
                if (m.key === activeKey) hideMap(); else showMap(m.key);
            });
            // Signed in: the map button and its favorite star sit together
            if (data.signedIn) {
                const group = document.createElement("span");
                group.className = "map-choice-group";
                group.append(button, favoriteButton(m));
                buttonsEl.appendChild(group);
            } else {
                buttonsEl.appendChild(button);
            }
        });

        // No maps at all: keep the page's own "none aligned yet" message
        if (!data.maps.length) return;

        // Nothing here: say so, and offer a way back to the maps
        emptyEl.replaceChildren();
        if (!here.length) {
            emptyEl.append(msg.noneHere + " ");
            const back = document.createElement("button");
            back.type = "button";
            back.className = "link-button";
            back.textContent = msg.showAll;
            back.addEventListener("click", showAllMaps);
            emptyEl.appendChild(back);
        }
    }

    // === FAVORITES (signed-in visitors only) ===
    // A star next to each map button: empty when not saved, filled when saved.
    // Saved maps and volumes are listed on the visitor's profile page.
    const csrfInput = document.querySelector("[name=csrfmiddlewaretoken]");

    function paintStar(star, m) {
        const label = m.year + " · " + m.title;
        star.textContent = m.favorite ? "★" : "☆";
        star.setAttribute("aria-pressed", String(m.favorite));
        star.setAttribute("aria-label", (m.favorite ? msg.unfavorite : msg.favorite).replace("%s", label));
        star.title = star.getAttribute("aria-label");
    }

    function favoriteButton(m) {
        const star = document.createElement("button");
        star.type = "button";
        star.className = "favorite-star";
        paintStar(star, m);
        star.addEventListener("click", function () {
            // Flip right away so it feels instant; undo it if the save fails
            const wanted = !m.favorite;
            m.favorite = wanted;
            paintStar(star, m);
            star.disabled = true;
            fetch(m.favoriteUrl, {
                method: "POST",
                headers: { "Content-Type": "application/json", "X-CSRFToken": csrfInput ? csrfInput.value : "" },
                body: JSON.stringify({ favorite: wanted }),
            }).then(function (response) {
                if (!response.ok) throw new Error(response.status);
                return response.json();
            }).then(function (result) {
                m.favorite = result.favorite;
            }).catch(function () {
                m.favorite = !wanted;
                statusEl.textContent = msg.favoriteError;
            }).finally(function () {
                star.disabled = false;
                paintStar(star, m);
            });
        });
        return star;
    }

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
    // A ?map=<id> or ?volume=<id> link opens it; otherwise zoom out to show every button
    if (data.selected !== null) showMap(data.selected); else showAllMaps();
})();
