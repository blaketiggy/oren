// This file will contain the JavaScript for the create page.

document.addEventListener('DOMContentLoaded', function () {
    const analysisStatus = document.getElementById('analysis-status');
    const analyzeButton = document.querySelector('button[hx-post="/analyze-htmx"]');

    if (analyzeButton) {
        document.body.addEventListener('htmx:beforeRequest', function (evt) {
            if (evt.detail.elt === analyzeButton) {
                analysisStatus.innerHTML = '<div class="alert alert-info"><span>🔍 Analyzing video... please wait.</span></div>';
                analysisStatus.classList.remove('hidden');
            }
        });

        document.body.addEventListener('htmx:afterRequest', function (evt) {
            if (evt.detail.elt === analyzeButton) {
                analysisStatus.classList.add('hidden');
            }
        });
    }
});
