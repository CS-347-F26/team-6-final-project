// Native HTML5 validation pop-ups for the map search form, including paired lat/lng checks.
document.addEventListener("DOMContentLoaded", () => {
    const form = document.querySelector(".search-form");
    if (!form) return;

    const container = form.closest(".search-container");
    const latInput = form.querySelector('input[name="lat"]');
    const lngInput = form.querySelector('input[name="lng"]');
    const pairMessage =
        (container && container.dataset.pairError) ||
        "Both latitude and longitude must be provided together.";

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

    form.addEventListener("submit", (event) => {
        if (latInput && lngInput) {
            if (latInput.validity.customError) latInput.setCustomValidity("");
            if (lngInput.validity.customError) lngInput.setCustomValidity("");
        }

        if (!form.checkValidity()) {
            event.preventDefault();
            form.reportValidity();
            return;
        }

        if (latInput && lngInput) {
            const hasLat = latInput.value.trim() !== "";
            const hasLng = lngInput.value.trim() !== "";
            if (hasLat !== hasLng) {
                const missing = hasLat ? lngInput : latInput;
                missing.setCustomValidity(pairMessage);
                event.preventDefault();
                missing.reportValidity();
            }
        }
    });
});
