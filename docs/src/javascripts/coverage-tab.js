/* The "Code Coverage" tab opens in a new tab or window, as the browser's settings decide for a link with
   target="_blank". Zensical has no option for a navigation entry to do that, so this sets the target on that link
   before the click is handled: the theme's instant navigation then leaves the link to the browser. */
document.addEventListener(
  "click",
  (event) => {
    const link = event.target instanceof Element ? event.target.closest('a[href$="coverage/index.html"]') : null;
    if (link) {
      link.target = "_blank";
      link.rel = "noopener";
    }
  },
  true,
);
