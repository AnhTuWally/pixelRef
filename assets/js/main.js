// pixelRef GitHub Pages interactive enhancements

document.addEventListener("DOMContentLoaded", () => {
  // Mobile navigation toggle
  const navToggle = document.querySelector(".nav-toggle");
  const navLinks = document.querySelector(".nav-links");
  if (navToggle && navLinks) {
    navToggle.addEventListener("click", () => {
      const isOpen = navLinks.classList.toggle("open");
      navToggle.setAttribute("aria-expanded", String(isOpen));
    });
  }

  // Feature showcase tabs
  const tabButtons = document.querySelectorAll("[data-tab]");
  const tabPanels = document.querySelectorAll("[data-panel]");
  tabButtons.forEach((btn) => {
    btn.addEventListener("click", () => {
      const target = btn.getAttribute("data-tab");
      tabButtons.forEach((b) => {
        b.classList.toggle("active", b === btn);
        b.setAttribute("aria-selected", String(b === btn));
      });
      tabPanels.forEach((panel) => {
        panel.classList.toggle("active", panel.getAttribute("data-panel") === target);
      });
    });
  });

  // Copy-to-clipboard for code blocks
  document.querySelectorAll(".copy-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const codeEl = btn.closest(".code-wrap")?.querySelector("pre code");
      if (!codeEl) return;
      try {
        await navigator.clipboard.writeText(codeEl.innerText.trim());
        const original = btn.textContent;
        btn.textContent = "Copied!";
        setTimeout(() => {
          btn.textContent = original;
        }, 1600);
      } catch {
        btn.textContent = "Copy failed";
      }
    });
  });

  // Screenshot lightbox
  const lightbox = document.getElementById("lightbox");
  const lightboxImg = document.getElementById("lightbox-img");
  const lightboxClose = document.getElementById("lightbox-close");
  if (lightbox && lightboxImg) {
    document.querySelectorAll("[data-zoomable]").forEach((img) => {
      img.addEventListener("click", () => {
        lightboxImg.src = img.src;
        lightboxImg.alt = img.alt;
        lightbox.classList.add("open");
      });
    });

    const closeLightbox = () => lightbox.classList.remove("open");
    lightbox.addEventListener("click", (e) => {
      if (e.target === lightbox || e.target === lightboxClose) {
        closeLightbox();
      }
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && lightbox.classList.contains("open")) {
        closeLightbox();
      }
    });
  }

  // Tutorial episode YouTube chapter jumping
  const episodeVideo = document.getElementById("episode-video");
  const chapterButtons = document.querySelectorAll(".chapter-btn[data-start]");
  if (episodeVideo && chapterButtons.length > 0) {
    chapterButtons.forEach((btn) => {
      btn.addEventListener("click", () => {
        const start = btn.getAttribute("data-start") || "0";
        const videoId = episodeVideo.dataset.videoId;
        const playlistId = episodeVideo.dataset.playlistId;
        if (!videoId) return;

        const params = new URLSearchParams({
          start,
          autoplay: "1",
          rel: "0",
        });
        if (playlistId) {
          params.set("list", playlistId);
        }
        episodeVideo.src = `https://www.youtube-nocookie.com/embed/${videoId}?${params.toString()}`;

        chapterButtons.forEach((b) => b.classList.toggle("active", b === btn));

        const videoCard = episodeVideo.closest(".video-card");
        if (videoCard) {
          const rect = videoCard.getBoundingClientRect();
          if (rect.top < 72 || rect.top > window.innerHeight * 0.65) {
            videoCard.scrollIntoView({ behavior: "smooth", block: "start" });
          }
        }
      });
    });
  }
});
