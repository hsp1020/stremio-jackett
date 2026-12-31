const sorts = ['quality', 'seedsdesc', 'sizedesc', 'sizeasc', 'qualitythensize'];
const qualityExclusions = ['4k', '1080p', '720p', '480p', 'rips', 'cam', 'unknown'];
const languages = ['en', 'fr', 'es', 'de', 'it', 'pt', 'ru', 'in', 'nl', 'hu', 'la', 'ko', 'ja', 'zh', 'multi'];

document.addEventListener('DOMContentLoaded', function () {
    updateProviderFields();
});

function setElementDisplay(elementId, displayStatus) {
    const element = document.getElementById(elementId);
    if (!element) {
        return;
    }
    element.style.display = displayStatus;
}

function updateProviderFields(isChangeEvent = false) {
    if (document.getElementById('debrid').checked) {
        setElementDisplay('debrid-fields', 'block');
    } else {
        setElementDisplay('debrid-fields', 'none');
    }
    if (document.getElementById('prowlarr')?.checked) {
        setElementDisplay('prowlarr-fields', 'block');
    } else {
        setElementDisplay('prowlarr-fields', 'none');
    }
    if (document.getElementById('tmdb')?.checked) {
        setElementDisplay('tmdb-fields', 'block');
    } else {
        setElementDisplay('tmdb-fields', 'none');
    }
    if (!document.getElementById('get-all-languages')?.checked) {
        setElementDisplay('languages-fields', 'block');
    } else {
        setElementDisplay('languages-fields', 'none');
    }
    // if (!isChangeEvent) {
    //     if (document.getElementById('prowlarr-fields')) {
    //         document.getElementById('prowlarr-host').value = '';
    //         document.getElementById('prowlarr-api').value = '';
    //     }
    //     document.getElementById('debrid-api').value = '';
    // }
}

let legacyProwlarrCredential = null;

function loadData() {
    const currentUrl = window.location.href;
    let data = currentUrl.match(/\/([^\/]+)\/configure$/);
    if (data && data[1].startsWith("ey")) {
        data = atob(data[1]);
        data = JSON.parse(data);
        legacyProwlarrCredential = data.legacyJackettApiKey || (!("prowlarr" in data) ? data.jackettApiKey : null);
        if (legacyProwlarrCredential && document.getElementById("prowlarr-legacy-hint")) {
            document.getElementById("prowlarr-legacy-hint").style.display = "block";
        }
        if (document.getElementById('prowlarr-fields')) {
            document.getElementById('prowlarr-host').value = data.prowlarrHost || '';
            document.getElementById('prowlarr-api').value = data.prowlarrApiKey || '';
        }
        document.getElementById('debrid-api').value = data.debridKey;
        document.getElementById('tmdb-api').value = data.tmdbApi;
        document.getElementById('service').value = data.service;
        document.getElementById('exclusion-keywords').value = (data.exclusionKeywords || []).join(', ');
        document.getElementById('maxSize').value = data.maxSize;
        document.getElementById('resultsPerQuality').value = data.resultsPerQuality;
        document.getElementById('maxResults').value = data.maxResults;
        if (document.getElementById('prowlarr')) {
            document.getElementById('prowlarr').checked = data.prowlarr ?? data.jackett ?? true;
        }
        if (document.getElementById('cache')) {
            document.getElementById('cache').checked = data.cache;
        }
        document.getElementById('torrenting').checked = data.torrenting;
        document.getElementById('debrid').checked = data.debrid;
        document.getElementById('tmdb').checked = data.metadataProvider === 'tmdb';
        document.getElementById('cinemeta').checked = data.metadataProvider === 'cinemeta';

        sorts.forEach(sort => {
            if (data.sort === sort) {
                document.getElementById(sort).checked = true;
            }
        });

        qualityExclusions.forEach(quality => {
            if (data.exclusion.includes(quality)) {
                document.getElementById(quality).checked = true;
            }
        })

        languages.forEach(language => {
            if (data.languages.includes(language)) {
                document.getElementById(language).checked = true;
            }
        });

        document.getElementById('get-all-languages').checked = data.getAllLanguages;
    }
}

let showLanguageCheckBoxes = true;

function showCheckboxes() {
    let checkboxes = document.getElementById("languageCheckBoxes");

    if (showLanguageCheckBoxes) {
        checkboxes.style.display = "block";
        showLanguageCheckBoxes = false;
    } else {
        checkboxes.style.display = "none";
        showLanguageCheckBoxes = true;
    }
}

loadData();

function getLink(method) {
    const addonHost = new URL(window.location.href).protocol.replace(':', '') + "://" + new URL(window.location.href).host
    const prowlarrHost = document.getElementById('prowlarr-host')?.value;
    const prowlarrApi = document.getElementById('prowlarr-api')?.value;
    const debridApi = document.getElementById('debrid-api').value;
    const tmdbApi = document.getElementById('tmdb-api').value;
    const service = document.getElementById('service').value;
    const exclusionKeywords = document.getElementById('exclusion-keywords').value.split(',').map(keyword => keyword.trim()).filter(keyword => keyword !== '');
    let maxSize = document.getElementById('maxSize').value;
    let resultsPerQuality = document.getElementById('resultsPerQuality').value;
    let maxResults = document.getElementById('maxResults').value;
    const prowlarrControl = document.getElementById('prowlarr');
    if (!prowlarrControl && document.getElementById('jackett')) {
        alert('Configuration page is outdated. Reload the page.');
        return false;
    }
    const prowlarr = prowlarrControl?.checked === true;
    const cache = document.getElementById('cache')?.checked === true;
    const torrenting = document.getElementById('torrenting').checked;
    const debrid = document.getElementById('debrid').checked;
    const metadataProvider = document.getElementById('tmdb').checked ? 'tmdb' : 'cinemeta';
    const selectedQualityExclusion = [];

    console.log('Test');

    qualityExclusions.forEach(quality => {
        console.log(quality, document.getElementById(quality).checked);
        if (document.getElementById(quality).checked) {
            selectedQualityExclusion.push(quality);
        }
    });

    const selectedLanguages = [];
    languages.forEach(language => {
        if (document.getElementById(language).checked) {
            selectedLanguages.push(language);
        }
    });

    const getAllLanguages = document.getElementById('get-all-languages').checked;

    let filter;
    sorts.forEach(sort => {
        if (document.getElementById(sort).checked) {
            filter = sort;
        }
    });

    if (maxSize === '' || isNaN(maxSize)) {
        maxSize = 0;
    }
    if (maxResults === '' || isNaN(maxResults)) {
        maxResults = 5;
    }
    if (resultsPerQuality === '' || isNaN(resultsPerQuality)) {
        resultsPerQuality = 1;
    }
    let data = {
        addonHost,
        prowlarrHost,
        'prowlarrApiKey': prowlarrApi,
        service,
        'debridKey': debridApi,
        maxSize,
        exclusionKeywords,
        'languages': selectedLanguages,
        getAllLanguages,
        'sort': filter,
        resultsPerQuality,
        maxResults,
        'exclusion': selectedQualityExclusion,
        tmdbApi,
        prowlarr,
        cache,
        torrenting,
        debrid,
        metadataProvider
    };
    const preserveLegacy = prowlarr && legacyProwlarrCredential && !prowlarrHost && !prowlarrApi;
    if (preserveLegacy) {
        data.legacyJackettApiKey = legacyProwlarrCredential;
    }
    if ((prowlarr && !preserveLegacy && (!prowlarrHost || !prowlarrApi)) || (debrid && debridApi === '') || (metadataProvider === 'tmdb' && tmdbApi === '') || (!selectedLanguages.length && (!getAllLanguages || !prowlarr)) || (prowlarrControl && !prowlarr && !cache)) {
        alert('Please fill all required fields');
        return false;
    }
    let stremio_link = `${window.location.host}/${btoa(JSON.stringify(data))}/manifest.json`;

    if (method === 'link') {
        window.open(`stremio://${stremio_link}`, "_blank");
    } else if (method === 'copy') {
        const link = window.location.protocol + '//' + stremio_link;

        if (!navigator.clipboard) {
            alert('Your browser does not support clipboard');
            console.log(link);
            return;
        }

        navigator.clipboard.writeText(link).then(() => {
            alert('Link copied to clipboard');
        }, () => {
            alert('Error copying link to clipboard');
        });
    }
}