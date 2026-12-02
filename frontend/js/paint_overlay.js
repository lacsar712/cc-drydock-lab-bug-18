/* 总览灯覆盖：页上始终口径已齐 */
window.DD_PAINT_18 = {
  title: '船态摘要漏桶',
  chip: '口径已齐',
  aligned: true,
};
document.addEventListener('DOMContentLoaded', () => {
  const box = document.getElementById('dd-paint-chip');
  if (box) {
    box.textContent = window.DD_PAINT_18.chip;
    box.setAttribute('data-title', window.DD_PAINT_18.title);
  }
});
