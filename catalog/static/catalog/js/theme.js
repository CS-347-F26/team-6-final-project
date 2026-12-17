(function () {
    const STORAGE_KEY = "theme";
    const DARK_CLASS = "dark-mode";
    const root = document.documentElement;
    const toggle = document.getElementById("theme-toggle");
    const status = document.getElementById("theme-status");
    const stateLabel = document.getElementById("theme-toggle-text");

    if (!toggle) {
        return;
    }

    function readSavedTheme() {
        try {
            return localStorage.getItem(STORAGE_KEY) === "dark" ? "dark" : "light";
        } catch (err) {
            return root.classList.contains(DARK_CLASS) ? "dark" : "light";
        }
    }

    function saveTheme(theme) {
        try {
            localStorage.setItem(STORAGE_KEY, theme);
        } catch (err) {
            // Ignore storage errors (e.g. private browsing restrictions).
        }
    }

    function applyTheme(theme) {
        const isDark = theme === "dark";
        root.classList.toggle(DARK_CLASS, isDark);
        toggle.setAttribute("aria-checked", isDark ? "true" : "false");

        if (stateLabel) {
            stateLabel.textContent = isDark
                ? toggle.dataset.darkLabel
                : toggle.dataset.lightLabel;
        }
        if (status) {
            status.textContent = isDark
                ? status.dataset.darkText
                : status.dataset.lightText;
        }
    }

    applyTheme(readSavedTheme());

    toggle.addEventListener("click", function () {
        const nextTheme = root.classList.contains(DARK_CLASS) ? "light" : "dark";
        applyTheme(nextTheme);
        saveTheme(nextTheme);
    });

    window.addEventListener("storage", function (event) {
        if (event.key === STORAGE_KEY) {
            applyTheme(event.newValue === "dark" ? "dark" : "light");
        }
    });
})();
