for (const carousel of document.querySelectorAll('[data-carousel]')) {
  const controls = carousel.nextElementSibling;
  const pages = carousel.querySelectorAll('img');
  const count = controls.querySelector('[data-count]');
  let current = 0;
  function go(index) {
    current = Math.max(0, Math.min(pages.length - 1, index));
    carousel.scrollTo({left: current * carousel.clientWidth, behavior: 'smooth'});
  }
  controls.querySelector('[data-prev]').addEventListener('click', () => go(current - 1));
  controls.querySelector('[data-next]').addEventListener('click', () => go(current + 1));
  carousel.addEventListener('scroll', () => {
    current = Math.round(carousel.scrollLeft / carousel.clientWidth);
    count.textContent = `${current + 1} / ${pages.length}`;
  }, {passive: true});
}
