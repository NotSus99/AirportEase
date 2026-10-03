// Initialize Lucide Icons after DOM content loads
document.addEventListener('DOMContentLoaded', () => {
  if (typeof lucide !== 'undefined') {
    lucide.createIcons();
  }
});

// Toggle Side-Drawer Visibility
function toggleDrawer() {
  const drawer = document.getElementById('sideDrawer');
  if (drawer) {
    drawer.classList.toggle('drawer-closed');
    drawer.classList.toggle('drawer-open');
  }
}