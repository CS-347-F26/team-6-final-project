document.addEventListener("DOMContentLoaded", () => {
    const form = document.querySelector("map-search-form");
    const clearBtn = document.getElementById("clear-search-btn");
    const resultsContainer = document.getElementById("map-results");
    const errorsContainer = document.getElementById("search-errors");

    if (!form || !resultsContainer) return;

    let activeController = null;

    function renderErrors(errors) {
        if (!errorsContainer) return;
        errorsContainer.innerHTML = "";
        if (!errors || errors.length === 0) return;

        const ul = document.createElement("ul");
        errors.forEach((msg) => {
            const li = document.createElement("li");
            li.textContent = msg;
            ul.appendChild(li);
        });
        errorsContainer.appendChild(ul);
    }

    async function runSearch(url, pushHistory = true) {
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
            renderErrors(data.errors);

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

    // Intercept both "Search Maps" click and pressing Enter in any input
    form.addEventListener("submit", (event) => {
        event.preventDefault();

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

    // Intercept "Clear" link so it also clears without reloading/jumping
    if (clearBtn) {
        clearBtn.addEventListener("click", (event) => {
            event.preventDefault();
            form.querySelectorAll("input").forEach((input) => {
                input.value = "";
            });
            const baseUrl = clearBtn.getAttribute("href") || window.location.pathname;
            runSearch(baseUrl, true);
        });
    }

    // Keep inputs and results synced if the user clicks browser Back/Forward
    window.addEventListener("popstate", () => {
        const params = new URLSearchParams(window.location.search);
        form.querySelectorAll("input[name]").forEach((input) => {
            input.value = params.get(input.name) || "";
        });
        runSearch(window.location.href, false);
    });
});