// Shared present-day base map for every Leaflet page (georeference tool, map viewer).
// Offers several free, no-API-key background maps and a Leaflet layers button
// (top right) to switch between them. The visitor's choice is remembered in
// localStorage so every map page opens with the same background.
//
// OpenStreetMap's standard tiles come from a volunteer-run server with a usage
// policy (https://operations.osmfoundation.org/policies/tiles/):
// - Requests must carry a Referer. Django's default Referrer-Policy (same-origin)
//   strips it, so referrerPolicy below sends just our origin (never the page path).
// - Show the OSM attribution, and don't disable the browser cache.
// If tiles show "Access blocked", check DevTools "Disable cache" and privacy
// extensions first. A busy public deployment should switch to a tile provider
// with an API key; to change providers, edit only this file.
(function () {
    "use strict";

    const STORAGE_KEY = "basemap";
    const OSM = '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors';
    const ESRI_CANVAS = "Tiles &copy; Esri &mdash; Esri, HERE, Garmin, &copy; OpenStreetMap contributors";

    // Every background on offer. Keys are what gets saved; labels can be
    // translated by the page (see addBasemap's options).
    const BASEMAPS = {
        streets: {
            label: "Streets",
            url: "https://tile.openstreetmap.org/{z}/{x}/{y}.png",
            options: { attribution: OSM },
        },
        light: {
            label: "Light",
            url: "https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Light_Gray_Base/MapServer/tile/{z}/{y}/{x}",
            options: { maxNativeZoom: 16, attribution: ESRI_CANVAS },
        },
        dark: {
            label: "Dark",
            url: "https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Dark_Gray_Base/MapServer/tile/{z}/{y}/{x}",
            options: { maxNativeZoom: 16, attribution: ESRI_CANVAS },
        },
        topo: {
            label: "Topographic",
            url: "https://{s}.tile.opentopomap.org/{z}/{x}/{y}.png",
            options: {
                maxNativeZoom: 17,
                attribution: OSM + ', <a href="http://viewfinderpanoramas.org">SRTM</a> | ' +
                    'Style &copy; <a href="https://opentopomap.org">OpenTopoMap</a> (CC-BY-SA)',
            },
        },
        satellite: {
            label: "Satellite",
            url: "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
            options: {
                attribution: "Tiles &copy; Esri &mdash; Source: Esri, Maxar, Earthstar Geographics, and the GIS User Community",
            },
        },
    };

    function savedChoice() {
        try {
            const key = localStorage.getItem(STORAGE_KEY);
            return key in BASEMAPS ? key : "streets";
        } catch (err) {
            return "streets"; // storage blocked (e.g. some private browsing modes)
        }
    }

    function saveChoice(key) {
        try {
            localStorage.setItem(STORAGE_KEY, key);
        } catch (err) {
            // Ignore: the choice just won't be remembered
        }
    }

    // Adds the background map plus the switcher to a Leaflet map.
    // options.labels: optional translated names, e.g. { streets: "Calles", ... }
    // Returns the layer that is shown first.
    window.addBasemap = function (map, options) {
        const labels = (options && options.labels) || {};
        const choices = {};  // label shown in the switcher -> tile layer
        const keyOf = new Map();  // tile layer -> saved key
        let first = null;
        const startKey = savedChoice();

        Object.keys(BASEMAPS).forEach(function (key) {
            const spec = BASEMAPS[key];
            // Every background zooms to 19. One whose tiles stop sooner
            // (maxNativeZoom) stretches its closest tiles instead of going blank,
            // so no choice is ever greyed out in the switcher.
            const layer = L.tileLayer(spec.url, Object.assign(
                { maxZoom: 19, referrerPolicy: "strict-origin-when-cross-origin" }, spec.options
            ));
            choices[labels[key] || spec.label] = layer;
            keyOf.set(layer, key);
            if (key === startKey) first = layer;
        });

        first.addTo(map);
        L.control.layers(choices, null, { position: "topright" }).addTo(map);
        map.on("baselayerchange", function (e) {
            if (keyOf.has(e.layer)) saveChoice(keyOf.get(e.layer));
        });
        return first;
    };
})();
