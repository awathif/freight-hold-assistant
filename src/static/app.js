"use strict";

const counts = document.querySelectorAll("[data-pending]");
if (counts.length) {
  async function refreshPending() {
    if (document.hidden) return;
    try {
      const response = await fetch("/review-count", {cache: "no-store", redirect: "error"});
      if (response.ok) {
        const data = await response.json();
        counts.forEach((count) => { count.textContent = data.pending; });
      }
    } catch {
      // The last count remains visible while the network is unavailable.
    }
  }
  document.addEventListener("visibilitychange", refreshPending);
  refreshPending();
  window.setInterval(refreshPending, 10000);
}

