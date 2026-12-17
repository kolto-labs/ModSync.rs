// Restore saved light/dark appearance before the page paints.
(function () {
  var root = document.documentElement;
  try {
    var saved = localStorage.getItem('modsync-site-theme');
    if (saved === 'light' || saved === 'dark') root.dataset.theme = saved;
    if (localStorage.getItem('modsync-site-style') === 'modsync') root.dataset.siteStyle = 'modsync';
  } catch (e) {}
  var light = root.dataset.theme === 'light';
  var colors = root.dataset.siteStyle === 'modsync' ? ['#000116', '#f5f5f5'] : ['#14110d', '#f5f0e6'];
  document.querySelector('meta[name="theme-color"]').content = colors[light ? 1 : 0];
})();
