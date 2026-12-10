// Native HTML5 validation pop-ups and dynamic fetch() filtering for the About page search form.
document.addEventListener("DOMContentLoaded", () => {
    const form = document.querySelector(".search-form");
    if (!form) return;

    const container = form.closest(".search-container");
    const clearBtn = form.querySelector(".clear-search");
    const resultsContainer = document.getElementById("map-results");
    const latInput = form.querySelector('input[name="lat"]');
    const lngInput = form.querySelector('input[name="lng"]');
    const pairMessage =
        (container && container.dataset.pairError) ||
        "Both latitude and longitude must be provided together.";

    let activeController = null;

    function renderServerErrors(errors, invalidFields) {
        if (!container) return;

        // Update per-field error highlight
        const invalidSet = new Set(invalidFields || []);
        form.querySelectorAll(".search-field").forEach((fieldWrap) => {
            const input = fieldWrap.querySelector("[name]");
            const isInvalid = input && invalidSet.has(input.name);
            fieldWrap.classList.toggle("has-error", Boolean(isInvalid));
        });

        let errorsBox = container.querySelector(".search-errors");
        if (!errors || errors.length === 0) {
            if (errorsBox) errorsBox.remove();
            return;
        }

        if (!errorsBox) {
            errorsBox = document.createElement("div");
            errorsBox.className = "search-errors";
            errorsBox.setAttribute("role", "alert");
            container.appendChild(errorsBox);
        }

        errorsBox.innerHTML = "";
        errors.forEach((msg) => {
            const p = document.createElement("p");
            p.className = "search-error";
            p.textContent = msg;
            errorsBox.appendChild(p);
        });
    }

    async function runSearch(url, pushHistory = true) {
        if (!resultsContainer) return;

        if (activeController) {
            activeController.abort();
        }
        activeController = new AbortController();
        resultsContainer.setAttribute("aria-busy", "true");

        try {
            const response = await fetch(url, {
                headers: { "X-Requested-With": "XMLHttpRequest" },
                signal: activeController.signal,
            });
            if (!response.ok) return;

            const data = await response.json();
            resultsContainer.innerHTML = data.html;
            renderServerErrors(data.errors, data.invalid_fields);

            if (pushHistory) {
                window.history.pushState({}, "", url);
            }
        } catch (err) {
            if (err.name !== "AbortError") {
                console.error("Search failed:", err);
            }
        } finally {
            resultsContainer.removeAttribute("aria-busy");
        }
    }

    const validatedInputs = form.querySelectorAll("input[data-validation-msg]");
    validatedInputs.forEach((input) => {
        input.addEventListener("invalid", () => {
            // Preserve cross-field custom errors; otherwise apply the field's message.
            if (!input.validity.customError && input.dataset.validationMsg) {
                input.setCustomValidity(input.dataset.validationMsg);
            }
        });

        input.addEventListener("input", () => {
            input.setCustomValidity("");
        });
    });

    if (latInput && lngInput) {
        const clearPairValidity = () => {
            if (latInput.validity.customError) latInput.setCustomValidity("");
            if (lngInput.validity.customError) lngInput.setCustomValidity("");
        };
        latInput.addEventListener("input", clearPairValidity);
        lngInput.addEventListener("input", clearPairValidity);
    }

    // The Show and Sort dropdowns apply as soon as they change
    form.querySelectorAll("select").forEach((select) => {
        select.addEventListener("change", () => form.requestSubmit());
    });

    // Handles both "Search Maps" button click and pressing Enter in any input
    form.addEventListener("submit", (event) => {
        event.preventDefault();

        if (latInput && lngInput) {
            if (latInput.validity.customError) latInput.setCustomValidity("");
            if (lngInput.validity.customError) lngInput.setCustomValidity("");
        }

        if (!form.checkValidity()) {
            form.reportValidity();
            return;
        }

        if (latInput && lngInput) {
            const hasLat = latInput.value.trim() !== "";
            const hasLng = lngInput.value.trim() !== "";
            if (hasLat !== hasLng) {
                const missing = hasLat ? lngInput : latInput;
                missing.setCustomValidity(pairMessage);
                missing.reportValidity();
                return;
            }
        }

        const params = new URLSearchParams();
        for (const [key, value] of new FormData(form).entries()) {
            if (value.trim() !== "") {
                params.append(key, value.trim());
            }
        }

        const baseUrl = form.getAttribute("action") || window.location.pathname;
        const queryString = params.toString();
        const url = queryString ? `${baseUrl}?${queryString}` : baseUrl;

        runSearch(url, true);
    });

    // Clear inputs and restore all maps without reloading or jumping to the top
    if (clearBtn) {
        clearBtn.addEventListener("click", (event) => {
            event.preventDefault();
            form.querySelectorAll("input, select").forEach((input) => {
                input.value = "";
                input.setCustomValidity("");
            });
            const baseUrl = clearBtn.getAttribute("href") || window.location.pathname;
            runSearch(baseUrl, true);
        });
    }

    // Paginate inside #map-results without full page reload
    if (resultsContainer) {
        resultsContainer.addEventListener("click", (event) => {
            const link = event.target.closest("a.page-link");
            if (!link) return;
            event.preventDefault();
            runSearch(link.href, true);
            const target = container || resultsContainer;
            target.scrollIntoView({ behavior: "smooth", block: "start" });
        });
    }

    // Keep inputs and results synced on browser Back/Forward
    window.addEventListener("popstate", () => {
        const params = new URLSearchParams(window.location.search);
        form.querySelectorAll("input[name], select[name]").forEach((input) => {
            input.value = params.get(input.name) || "";
            input.setCustomValidity("");
        });
        runSearch(window.location.href, false);
    });
});
