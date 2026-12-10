// Favorite star on a map's details page (signed-in visitors only).
// Empty star (☆) when not saved, filled star (★) when saved; saved maps are
// listed on the visitor's profile page.
(function () {
    "use strict";

    const csrfInput = document.querySelector("[name=csrfmiddlewaretoken]");
    const statusEl = document.getElementById("favorite-status");

    function paint(star, on) {
        const label = on ? star.dataset.on : star.dataset.off;
        star.dataset.favorite = String(on);
        star.textContent = on ? "★" : "☆";
        star.setAttribute("aria-pressed", String(on));
        star.setAttribute("aria-label", label);
        star.title = label;
    }

    document.querySelectorAll(".favorite-star").forEach(function (star) {
        star.addEventListener("click", function () {
            // Flip right away so it feels instant; undo it if the save fails
            const wanted = star.dataset.favorite !== "true";
            paint(star, wanted);
            star.disabled = true;
            statusEl.textContent = "";
            fetch(star.dataset.url, {
                method: "POST",
                headers: { "Content-Type": "application/json", "X-CSRFToken": csrfInput ? csrfInput.value : "" },
                body: JSON.stringify({ favorite: wanted }),
            }).then(function (response) {
                if (!response.ok) throw new Error(response.status);
                return response.json();
            }).then(function (result) {
                paint(star, result.favorite);
            }).catch(function () {
                paint(star, !wanted);
                statusEl.textContent = statusEl.dataset.error;
            }).finally(function () {
                star.disabled = false;
            });
        });
    });
})();
