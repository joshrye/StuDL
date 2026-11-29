// StuDL browser bridge (ported from StudocuHack content scripts).
// Installed onto window.__StuDL inside the target Studocu tab via zendriver.

(function () {
    'use strict';

    if (window.__StuDL && window.__StuDL._initialized) return;

    const DOC_ASSETS = 'https://doc-assets.studocu.com/';

    const SELECTORS = {
        banners: [
            '.banner-wrapper',
            '[class*="InlineBanner_inline-banner"]',
            '[class*="PremiumBannerBlobWrapper"]',
            '[class*="PremiumPageClarificationBanner"]',
            '[class*="PremiumBannerHeader"]',
            '[class*="PremiumBannerBenefitsList"]',
            '[class*="PremiumBannerButtons"]',
            '[data-test-selector="modal-document-viewer-preview-message"]',
            '[data-test-selector="preview-banner-upgrade-first-cta"]',
            '[data-test-selector="preview-banner-upload-second-cta"]',
            '._95f5f1767857',
            '._3273140306b6',
            '._8690b6fc16a3',
            '._4d5ecd011027',
            '[class*="premium-banner-wrapper"]',
            '[class*="PremiumBannerWrapper"]',
            '[class*="premiumBannerWrapper"]',
            '[class*="ViewerContainer_premium"]',
        ],
        premiumBadges: [
            '[class*="PremiumBadge"]',
            '[class*="premium-badge"]',
            '[class*="premiumBadge"]',
            '[class*="PremiumLabel"]',
            '[class*="premiumLabel"]',
            '[class*="premium-label"]',
            '[class*="PremiumTag"]',
            '[class*="premiumTag"]',
            '[class*="premium-tag"]',
            '[class*="premium_tag"]',
            '[class*="premium_badge"]',
            '[class*="PremiumIcon"]',
            '[class*="premiumIcon"]',
            '[class*="premium-icon"]',
            '[data-test-selector*="premium-badge"]',
            '[data-test-selector*="premium-tag"]',
            '[data-test-selector*="premium-label"]',
        ],
    };

    const state = {
        _initialized: true,
        _docAccess: null,
        _captured: [],
        _savedScroll: null,
        _imageTargets: [],
    };

    function removeMatching(list, root) {
        const scope = root || document;
        list.forEach(function (selector) {
            try {
                scope.querySelectorAll(selector).forEach(function (el) { el.remove(); });
            } catch (e) { /* invalid selector */ }
        });
    }

    function pickParam(sp, keys) {
        if (!sp) return '';
        for (let i = 0; i < keys.length; i++) {
            const k = keys[i];
            if (typeof sp[k] === 'string' && sp[k]) return sp[k];
        }
        return '';
    }

    function parseDocumentAccess(da, doc) {
        if (!da || !da.objectKey || !da.signedQueryParams) return null;
        const sp = da.signedQueryParams;
        const pageParams = {};
        if (Array.isArray(sp.pages)) {
            sp.pages.forEach(function (p) {
                if (p && p.pageNumber && typeof p.signedQueryParams === 'string') {
                    pageParams[p.pageNumber] = p.signedQueryParams;
                }
            });
        }
        return {
            objectKey: da.objectKey,
            bgParams: pickParam(sp, ['png', 'global']),
            pageParams: pageParams,
            blurredParams: pickParam(sp, ['blurredPage', 'global']),
            hasBlurredPages: !!da.hasBlurredPages,
            pageCount: doc ? (doc.numberOfPages || doc.pageCount || 0) : 0,
            hasTextLayer: Array.isArray(sp.pages),
            title: (doc && typeof doc.title === 'string') ? doc.title.trim() : '',
        };
    }

    function getDocumentAccessData() {
        if (state._docAccess) return state._docAccess;
        try {
            const el = document.querySelector('#__NEXT_DATA__');
            if (!el) return null;
            const data = JSON.parse(el.textContent);
            const props = data && data.props && data.props.pageProps;
            state._docAccess = parseDocumentAccess(props && props.documentAccess, props && props.document);
        } catch (e) {
            state._docAccess = null;
        }
        return state._docAccess;
    }

    function bgImageUrl(a, pageNum) {
        if (!a || !a.bgParams) return '';
        return DOC_ASSETS + a.objectKey + '/html/bg' + pageNum.toString(16) + '.png' + a.bgParams;
    }

    function pageTextUrl(a, pageNum) {
        if (!a) return '';
        const param = a.pageParams[pageNum];
        if (!param) return '';
        return DOC_ASSETS + a.objectKey + '/html/' + a.objectKey + pageNum + '.page' + param;
    }

    function blurredPageUrl(a, pageNum) {
        if (!a || !a.blurredParams) return '';
        return DOC_ASSETS + a.objectKey + '/html/pages/blurred/page' + pageNum + '.webp' + a.blurredParams;
    }

    function isTextGated(a, pageNum) {
        return !!(a && a.hasTextLayer && !a.pageParams[pageNum]);
    }

    function deblurUrl(url) {
        if (!url || url.indexOf('/blurred/') === -1) return null;
        return url.replace('/pages/blurred/', '/pages/').replace('/blurred/', '/');
    }

    function gatedNoteText(pageNum) {
        return 'Page ' + pageNum + ' is premium-locked. Studocu does not send the text ' +
            'of this page to non-subscribers, so it cannot be unblurred.';
    }

    function createGatedNote(pageNum) {
        const note = document.createElement('div');
        note.setAttribute('data-sh-gated-note', String(pageNum));
        note.className = 'sh-gated-note';
        note.textContent = gatedNoteText(pageNum);
        return note;
    }

    function viewerPages() {
        const all = document.querySelectorAll('.pf');
        return Array.prototype.filter.call(all, function (pf) {
            return !pf.closest('#sh-dl-overlay');
        });
    }

    function getScroller() {
        const candidates = [document.getElementById('viewer-wrapper'), document.getElementById('document-wrapper')];
        for (let i = 0; i < candidates.length; i++) {
            const el = candidates[i];
            if (!el || el.scrollHeight <= el.clientHeight + 1) continue;
            const oy = getComputedStyle(el).overflowY;
            if (oy === 'auto' || oy === 'scroll') return el;
        }
        return document.scrollingElement || document.documentElement;
    }

    function saveScroll() {
        const el = getScroller();
        return { el: el, top: el ? el.scrollTop : 0, y: window.scrollY || 0 };
    }

    function restoreScroll(saved) {
        if (!saved) return;
        try { if (saved.el) saved.el.scrollTop = saved.top; } catch (e) { /* detached */ }
        try { window.scrollTo(0, saved.y); } catch (e) { /* not scrollable */ }
    }

    function hasTextSpans(pf) {
        return pf.querySelectorAll('span').length > 3;
    }

    function imgLoaded(img) {
        return !!(img && img.complete && img.naturalWidth > 0);
    }

    function getTitle() {
        const h1 = document.querySelector('h1');
        if (h1 && h1.textContent.trim()) return h1.textContent.trim();
        const a = getDocumentAccessData();
        if (a && a.title) return a.title;
        return document.title || 'document';
    }

    function injectStyle(cssText) {
        let style = document.getElementById('studl-style');
        if (!style) {
            style = document.createElement('style');
            style.id = 'studl-style';
            (document.head || document.documentElement).appendChild(style);
        }
        style.textContent = cssText;
    }

    function cleanupRunAll() {
        removeMatching(SELECTORS.banners);
        removeMatching(SELECTORS.premiumBadges);
        const modal = document.querySelector('#modal-overlay');
        if (modal) modal.style.display = 'none';
        const recommendations = document.querySelector('#viewer-recommendations');
        if (recommendations && recommendations.parentNode) {
            recommendations.parentNode.remove();
        }
    }

    function stripBlurClasses(el) {
        Array.from(el.classList).forEach(function (cls) {
            if (cls.indexOf('blurred') !== -1 || cls.indexOf('Blurred') !== -1) {
                el.classList.remove(cls);
            }
        });
    }

    function showImg(img) {
        img.loading = 'eager';
        img.style.filter = 'none';
        img.style.opacity = '1';
        img.style.visibility = 'visible';
    }

    function setSrcFromCandidates(img, candidates) {
        let i = 0;
        (function tryNext() {
            if (i >= candidates.length) return;
            const url = candidates[i++];
            if (!url) return tryNext();
            img.onerror = tryNext;
            img.onload = function () { img.onerror = null; };
            img.src = url;
        })();
    }

    function unblurImages(root) {
        const scope = root || document;
        scope.querySelectorAll(root ? 'img' : '.pf img').forEach(function (img) {
            if (img.dataset.shUnblurred) return;
            const curSrc = img.getAttribute('src');
            const clearSrc = deblurUrl(curSrc);
            if (clearSrc) {
                img.dataset.shUnblurred = '1';
                img.removeAttribute('srcset');
                showImg(img);
                setSrcFromCandidates(img, [clearSrc, curSrc]);
            }
            const clearData = deblurUrl(img.getAttribute('data-src'));
            if (clearData) {
                img.setAttribute('data-src', clearData);
                img.dataset.shUnblurred = '1';
            }
            const ss = img.getAttribute('srcset');
            if (ss && ss.indexOf('/blurred/') !== -1) {
                img.setAttribute('srcset', ss.replace(/\/pages\/blurred\//g, '/pages/').replace(/\/blurred\//g, '/'));
                img.dataset.shUnblurred = '1';
            }
        });
    }

    function removeBlur(targetPf) {
        const pfs = targetPf ? [targetPf] : Array.from(document.querySelectorAll('.pf'));
        pfs.forEach(function (pf) {
            pf.style.filter = 'none';
            pf.style.webkitFilter = 'none';
            pf.style.opacity = '1';
            pf.style.userSelect = 'auto';
            pf.style.pointerEvents = 'auto';
            pf.style.clipPath = 'none';
            pf.style.webkitClipPath = 'none';
            pf.classList.add('nofilter');
            stripBlurClasses(pf);
        });

        const scope = targetPf || document;
        scope.querySelectorAll('.page-content').forEach(function (page) {
            page.style.filter = 'none';
            page.style.webkitFilter = 'none';
            page.style.opacity = '1';
            page.style.userSelect = 'auto';
            page.style.pointerEvents = 'auto';
            page.style.visibility = 'visible';
            page.style.clipPath = 'none';
            page.style.webkitClipPath = 'none';
            page.style.maskImage = 'none';
            page.style.webkitMaskImage = 'none';
            page.style.color = '';
            page.classList.add('nofilter');
            stripBlurClasses(page);

            let ancestor = page.parentElement;
            let depth = 0;
            while (ancestor && ancestor.id !== 'page-container' && ancestor !== document.body && depth < 10) {
                const cs = getComputedStyle(ancestor);
                if (cs.filter !== 'none' || cs.opacity !== '1') {
                    ancestor.style.filter = 'none';
                    ancestor.style.webkitFilter = 'none';
                    ancestor.style.opacity = '1';
                }
                stripBlurClasses(ancestor);
                ancestor = ancestor.parentElement;
                depth++;
            }

            page.querySelectorAll('img').forEach(function (img) {
                img.style.width = '100%';
                img.style.height = 'auto';
                img.style.opacity = '1';
                img.style.filter = 'none';
                img.style.visibility = 'visible';
            });

            if (page.parentNode) {
                Array.from(page.parentNode.children).forEach(function (sibling) {
                    if (sibling === page) return;
                    const cn = typeof sibling.className === 'string' ? sibling.className : '';
                    if (cn.indexOf('PremiumPageClarification') !== -1 ||
                        cn.indexOf('blurred') !== -1 ||
                        cn.indexOf('Blurred') !== -1 ||
                        cn.indexOf('premium-banner') !== -1) {
                        sibling.remove();
                    }
                });
            }
        });

        scope.querySelectorAll('[class*="blurred-image-wrapper"], [class*="BlurredImage"], [class*="blurred-page"]').forEach(function (el) {
            el.style.filter = 'none';
            el.style.opacity = '1';
            el.style.visibility = 'visible';
            stripBlurClasses(el);
        });

        if (!targetPf) {
            document.querySelectorAll('.blurred-container').forEach(function (el) {
                el.classList.remove('blurred-container');
            });

            document.querySelectorAll('#modal-overlay, [class*="PremiumOverlay"], [class*="premium-overlay"]').forEach(function (el) {
                el.style.display = 'none';
            });
        }

        unblurImages(targetPf);
    }

    function patchReactBlurState(targetPf) {
        const pfs = targetPf ? [targetPf] : Array.from(document.querySelectorAll('.pf'));
        pfs.forEach(function (pf) {
            try {
                const fiberKey = Object.keys(pf).find(function (k) {
                    return k.startsWith('__reactFiber$') || k.startsWith('__reactInternalInstance');
                });
                if (!fiberKey) return;
                let fiber = pf[fiberKey];
                let depth = 0;
                while (fiber && depth < 10) {
                    if (fiber.memoizedProps && 'isBlurred' in fiber.memoizedProps) {
                        fiber.memoizedProps.isBlurred = false;
                        fiber.memoizedProps.hasBlurredImage = false;
                        break;
                    }
                    fiber = fiber.return;
                    depth++;
                }
            } catch (e) { /* not a React node */ }
        });
    }

    function patchNextData() {
        try {
            const el = document.querySelector('#__NEXT_DATA__');
            if (!el) return;
            getDocumentAccessData();
            const data = JSON.parse(el.textContent);
            if (data.props && data.props.pageProps && data.props.pageProps.documentAccess) {
                data.props.pageProps.documentAccess.hasBlurredPages = false;
            }
            el.textContent = JSON.stringify(data);
        } catch (e) { /* ignore */ }
    }

    function sanitizePageHtml(html) {
        const doc = new DOMParser().parseFromString(html, 'text/html');
        doc.querySelectorAll('script, iframe, object, embed, link, style').forEach(function (el) { el.remove(); });
        doc.querySelectorAll('*').forEach(function (el) {
            Array.from(el.attributes).forEach(function (attr) {
                const name = attr.name.toLowerCase();
                if (name.startsWith('on')) {
                    el.removeAttribute(attr.name);
                } else if ((name === 'src' || name === 'href') && /^\s*javascript:/i.test(attr.value)) {
                    el.removeAttribute(attr.name);
                }
            });
        });
        return doc.body;
    }

    function injectPageText(a, pf, pageNum) {
        const url = pageTextUrl(a, pageNum);
        if (!url) return;
        if (pf.dataset.shTextTried) return;
        pf.dataset.shTextTried = '1';
        let request;
        try {
            request = fetch(url, { credentials: 'omit' });
        } catch (e) {
            return;
        }
        request
            .then(function (r) { return r.ok ? r.text() : null; })
            .then(function (html) {
                if (html && html.indexOf('<span') !== -1 && !hasTextSpans(pf)) {
                    const body = sanitizePageHtml(html);
                    const bg = bgImageUrl(a, pageNum);
                    body.querySelectorAll('img').forEach(function (img) {
                        const s = img.getAttribute('src') || '';
                        if (bg && /^bg[0-9a-f]+\.png$/i.test(s)) {
                            img.setAttribute('src', bg);
                            img.loading = 'eager';
                        }
                    });
                    pf.replaceChildren.apply(pf, Array.from(body.childNodes));
                    pf.style.filter = 'none';
                    pf.style.opacity = '1';
                    pf.classList.add('nofilter');
                }
            })
            .catch(function () {});
    }

    function forceEagerImg(img, candidates) {
        showImg(img);
        const cur = img.getAttribute('src') || '';
        const clear = deblurUrl(cur);
        if (clear && !img.dataset.shUnblurred) {
            img.dataset.shUnblurred = '1';
            img.removeAttribute('srcset');
            setSrcFromCandidates(img, [clear].concat(candidates).concat([cur]));
            return;
        }
        if (imgLoaded(img)) return;
        const attempts = +(img.dataset.shForced || 0);
        if (attempts >= 3) return;
        img.dataset.shForced = attempts + 1;
        const target = (cur && cur.indexOf('/html/bg') !== -1) ? cur : (candidates[0] || cur);
        if (target) {
            img.removeAttribute('srcset');
            img.removeAttribute('data-src');
            img.src = '';
            img.src = target;
        }
    }

    function injectPageImage(pf, candidates) {
        if (pf.querySelector('img')) return;
        if (pf.dataset.shInjecting) return;
        if ((+(pf.dataset.shFail || 0)) >= 3) return;
        pf.dataset.shInjecting = '1';
        let i = 0;
        (function tryNext() {
            if (i >= candidates.length) {
                pf.dataset.shInjecting = '';
                pf.dataset.shFail = (+(pf.dataset.shFail || 0)) + 1;
                return;
            }
            const url = candidates[i++];
            const img = new Image();
            img.loading = 'eager';
            img.onload = function () {
                pf.dataset.shInjecting = '';
                if (!pf.querySelector('img')) {
                    img.className = 'bi x0 y0 w1 h1';
                    img.alt = '';
                    img.dataset.shInjectedImg = '1';
                    img.style.cssText = 'position:absolute;top:0;left:0;width:100%;height:100%;' +
                        'opacity:1;filter:none;visibility:visible;';
                    pf.style.filter = 'none';
                    pf.style.opacity = '1';
                    pf.appendChild(img);
                }
            };
            img.onerror = tryNext;
            img.src = url;
        })();
    }

    function markGatedPage(a, pf, pageNum) {
        if (pf.querySelector('[data-sh-gated-note]')) return;
        const blurUrl = blurredPageUrl(a, pageNum);
        let img = pf.querySelector('img');
        if (!img && blurUrl) {
            img = document.createElement('img');
            img.className = 'bi x0 y0 w1 h1';
            img.alt = '';
            img.dataset.shInjectedImg = '1';
            img.style.cssText = 'position:absolute;top:0;left:0;width:100%;height:100%;';
            pf.appendChild(img);
        }
        if (img && blurUrl) {
            const cur = img.getAttribute('src') || '';
            if (cur.indexOf('/pages/blurred/') === -1) {
                img.removeAttribute('srcset');
                img.setAttribute('src', blurUrl);
            }
            showImg(img);
        }
        pf.appendChild(createGatedNote(pageNum));
    }

    function ensureAllPagesLoaded(onlyIndex) {
        const a = getDocumentAccessData();
        if (!a) return;
        const pfs = viewerPages();
        pfs.forEach(function (pf, idx) {
            if (typeof onlyIndex === 'number' && idx !== onlyIndex) return;
            const pageNum = idx + 1;
            const bgUrl = bgImageUrl(a, pageNum);
            const candidates = bgUrl ? [bgUrl] : [];

            const imgs = pf.querySelectorAll('img');
            if (imgs.length > 1) {
                const ours = pf.querySelector('img[data-sh-injected-img]');
                const real = Array.prototype.find.call(imgs, function (im) {
                    return !im.dataset.shInjectedImg && imgLoaded(im);
                });
                if (ours && real) ours.remove();
            }

            if (isTextGated(a, pageNum)) {
                markGatedPage(a, pf, pageNum);
                return;
            }
            if (a.hasTextLayer && !hasTextSpans(pf)) {
                injectPageText(a, pf, pageNum);
            }
            const img = pf.querySelector('img');
            if (img) { forceEagerImg(img, candidates); return; }
            if (hasTextSpans(pf)) return;
            if (candidates.length) injectPageImage(pf, candidates);
        });
    }

    function resolvePageAssets() {
        const a = getDocumentAccessData();
        if (a && a.bgParams) {
            return {
                bgUrl: function (n) { return bgImageUrl(a, n); },
                blurUrl: function (n) { return blurredPageUrl(a, n); },
                isGated: function (n) { return isTextGated(a, n); },
            };
        }
        const imgs = document.querySelectorAll('.pf img');
        for (let i = 0; i < imgs.length; i++) {
            const s = imgs[i].src || '';
            if (s.indexOf('/bg') !== -1 && s.indexOf('doc-assets') !== -1 && imgs[i].naturalWidth > 600) {
                const m = s.match(/(.*?\/bg)[0-9a-f]+(\.png\?.*)/i);
                if (m) {
                    return {
                        bgUrl: function (n) { return m[1] + n.toString(16) + m[2]; },
                        blurUrl: function () { return ''; },
                        isGated: function () { return false; },
                    };
                }
            }
        }
        return null;
    }

    function pageRendered(pf, gated) {
        if (gated) {
            const img = pf.querySelector('img');
            return !!pf.querySelector('[data-sh-gated-note]') && (!img || imgLoaded(img));
        }
        return pf.innerHTML.length > 500 && (hasTextSpans(pf) || imgLoaded(pf.querySelector('img')));
    }

    function assembleContainer(capturedPages, assets) {
        const container = document.createElement('div');
        container.className = 'p2hv';

        capturedPages.forEach(function (pf, idx) {
            if (!pf) return;
            const pageNum = idx + 1;
            pf.removeAttribute('style');
            pf.querySelectorAll('.download-button-1, [data-studocuhack]').forEach(function (e) { e.remove(); });
            pf.querySelectorAll('[style]').forEach(function (e) {
                const st = e.getAttribute('style') || '';
                if (/display:\s*none/i.test(st)) {
                    e.setAttribute('style', st.replace(/display:\s*none/ig, 'display:block'));
                }
            });

            if (assets) {
                let img = pf.querySelector('img.bi') || pf.querySelector('img');
                const cur = img ? (img.getAttribute('src') || '') : '';
                if (!img) {
                    img = document.createElement('img');
                    img.className = 'bi x0 y0 w1 h1';
                    (pf.querySelector('.pc') || pf).appendChild(img);
                }
                if (assets.isGated(pageNum)) {
                    const blur = assets.blurUrl(pageNum);
                    if (cur.indexOf('/pages/blurred/') === -1 && blur) img.setAttribute('src', blur);
                    if (!pf.querySelector('[data-sh-gated-note]')) pf.appendChild(createGatedNote(pageNum));
                } else {
                    const clear = deblurUrl(cur);
                    const bg = assets.bgUrl(pageNum);
                    if (clear || bg) img.setAttribute('src', clear || bg);
                }
                img.removeAttribute('srcset');
                img.removeAttribute('data-src');
            }

            pf.querySelectorAll('.page-content').forEach(function (pc) {
                pc.style.setProperty('display', 'block', 'important');
                pc.style.setProperty('filter', 'none', 'important');
                pc.style.setProperty('visibility', 'visible', 'important');
                pc.style.setProperty('opacity', '1', 'important');
            });
            container.appendChild(pf);
        });
        return container;
    }

    function applyPageSizes(container) {
        const pfs = container.querySelectorAll('.pf');
        const rules = [];
        const names = {};
        pfs.forEach(function (pf) {
            const r = pf.getBoundingClientRect();
            const w = Math.ceil(r.width - 0.01);
            const h = Math.ceil(r.height - 0.01);
            if (!(w > 0 && h > 0)) return;
            const key = w + 'x' + h;
            if (!names[key]) {
                names[key] = 'sh-page-' + (rules.length + 1);
                rules.push('@page ' + names[key] + '{size:' + w + 'px ' + h + 'px;margin:0;}');
            }
            pf.style.setProperty('page', names[key]);
        });
        let style = document.getElementById('sh-dl-page-size');
        if (!style) {
            style = document.createElement('style');
            style.id = 'sh-dl-page-size';
            document.head.appendChild(style);
        }
        style.textContent = rules.join('');
        return style.textContent;
    }

    function fetchDataUri(url) {
        return fetch(url, { credentials: 'omit' })
            .then(function (r) { return r.ok ? r.blob() : null; })
            .then(function (blob) {
                if (!blob || blob.size === 0) return null;
                return new Promise(function (resolve) {
                    const fr = new FileReader();
                    fr.onload = function () { resolve(fr.result); };
                    fr.onerror = function () { resolve(null); };
                    fr.readAsDataURL(blob);
                });
            })
            .catch(function () { return null; });
    }

    async function embedImages(root) {
        const targets = Array.prototype.filter.call(root.querySelectorAll('img'), function (img) {
            const s = img.getAttribute('src') || '';
            return s.indexOf('doc-assets') !== -1 || s.indexOf('/bg') !== -1;
        });
        state._imageTargets = targets;
        const urls = Array.from(new Set(targets.map(function (img) { return img.getAttribute('src'); }).filter(Boolean)));
        const map = {};
        const failed = [];
        let next = 0;
        const CONCURRENCY = 6;

        async function worker() {
            while (next < urls.length) {
                const url = urls[next++];
                const dataUri = await fetchDataUri(url);
                if (dataUri) {
                    map[url] = dataUri;
                } else {
                    failed.push(url);
                }
            }
        }

        const workers = [];
        for (let c = 0; c < Math.min(CONCURRENCY, urls.length); c++) {
            workers.push(worker());
        }
        await Promise.all(workers);

        targets.forEach(function (img) {
            const s = img.getAttribute('src');
            if (s && map[s]) {
                img.setAttribute('src', map[s]);
                img.removeAttribute('srcset');
            }
        });
        return {
            totalUrls: urls.length,
            embeddedCount: Object.keys(map).length,
            failedUrls: failed,
        };
    }

    async function waitForImagesAndFonts(container, timeoutMs) {
        const limit = timeoutMs || 5000;
        const fontPromise = (document.fonts && document.fonts.ready)
            ? document.fonts.ready.catch(function () {})
            : Promise.resolve();

        const imgs = Array.from(container.querySelectorAll('img'));
        const imgPromises = imgs.map(function (img) {
            if (img.complete) return Promise.resolve();
            return new Promise(function (resolve) {
                const done = function () { resolve(); };
                img.addEventListener('load', done, { once: true });
                img.addEventListener('error', done, { once: true });
            });
        });

        await Promise.race([
            Promise.all([fontPromise, Promise.all(imgPromises)]),
            new Promise(function (resolve) { setTimeout(resolve, limit); }),
        ]);
    }

    // ------------------------------------------------------------------
    // Public bridge API called from Python via zendriver
    // ------------------------------------------------------------------

    state.getStatus = function () {
        const nextEl = document.querySelector('#__NEXT_DATA__');
        let nextParsed = null;
        if (nextEl) {
            try { nextParsed = JSON.parse(nextEl.textContent); } catch (e) { nextParsed = null; }
        }
        const pfs = viewerPages();
        const hasContainer = !!document.querySelector('.p2hv');
        const bodyText = (document.body && document.body.innerText ? document.body.innerText : '').slice(0, 1500).toLowerCase();
        const titleLower = (document.title || '').toLowerCase();
        const hasAuthWall = !!document.querySelector('dialog[open][class*="AuthWall"]:not([class*="hideable"])');
        const isAccessBlocked = !nextEl && pfs.length === 0 && (
            titleLower.indexOf('access blocked') !== -1 ||
            bodyText.indexOf('access blocked') !== -1 ||
            bodyText.indexOf('just a moment') !== -1 ||
            bodyText.indexOf('verify you are human') !== -1 ||
            bodyText.indexOf('403 forbidden') !== -1
        );
        const access = getDocumentAccessData();
        return {
            readyState: document.readyState,
            url: location.href,
            title: getTitle(),
            hasNextData: !!nextEl,
            hasValidNextData: !!(nextParsed && nextParsed.props && nextParsed.props.pageProps),
            hasContainer: hasContainer,
            viewerPageCount: pfs.length,
            hasAuthWall: hasAuthWall,
            isAccessBlocked: isAccessBlocked,
            accessData: access,
        };
    };

    state.prepareDocument = function (cssText) {
        if (cssText) injectStyle(cssText);
        const access = getDocumentAccessData();
        patchNextData();
        cleanupRunAll();
        removeBlur();
        patchReactBlurState();
        ensureAllPagesLoaded();
        state._captured = [];
        state._savedScroll = saveScroll();
        return {
            title: getTitle(),
            viewerPageCount: viewerPages().length,
            accessData: access,
        };
    };

    state.capturePage = async function (index, timeoutMs) {
        const pfs = viewerPages();
        if (index < 0 || index >= pfs.length) {
            throw new Error('Page index out of range: ' + index + ' / ' + pfs.length);
        }
        const pf = pfs[index];
        const pageNum = index + 1;
        const a = getDocumentAccessData();
        const gated = isTextGated(a, pageNum);
        const maxWait = timeoutMs || 4500;

        try { pf.scrollIntoView({ behavior: 'instant', block: 'center' }); } catch (e) { /* detached */ }
        removeBlur(pf);
        patchReactBlurState(pf);
        ensureAllPagesLoaded(index);

        let lastLen = -1;
        let stable = 0;
        let timedOut = false;
        const start = Date.now();

        while (true) {
            removeBlur(pf);
            ensureAllPagesLoaded(index);
            const len = pf.innerHTML.length;
            if (pageRendered(pf, gated)) {
                if (len === lastLen) {
                    stable++;
                } else {
                    stable = 0;
                    lastLen = len;
                }
                if (stable >= 2) break;
            }
            if (Date.now() - start >= maxWait) {
                timedOut = true;
                break;
            }
            await new Promise(function (resolve) { setTimeout(resolve, 120); });
        }

        state._captured[index] = pf.cloneNode(true);
        const img = pf.querySelector('img');
        const r = pf.getBoundingClientRect();
        return {
            index: index,
            pageNum: pageNum,
            gated: gated,
            hasText: hasTextSpans(pf),
            imgLoaded: imgLoaded(img),
            htmlLen: pf.innerHTML.length,
            width: Math.round(r.width),
            height: Math.round(r.height),
            timedOut: timedOut,
        };
    };

    state.buildOverlay = async function () {
        restoreScroll(state._savedScroll);
        const existing = document.getElementById('sh-dl-overlay');
        if (existing) existing.remove();

        const assets = resolvePageAssets();
        const container = assembleContainer(state._captured, assets);
        const embedInfo = await embedImages(container);

        const overlay = document.createElement('div');
        overlay.id = 'sh-dl-overlay';
        const pagesEl = document.createElement('div');
        pagesEl.className = 'sh-dl-pages';
        pagesEl.appendChild(container);
        overlay.appendChild(pagesEl);

        document.body.appendChild(overlay);
        document.body.classList.add('sh-dl-open');
        document.documentElement.classList.add('sh-dl-open');

        await waitForImagesAndFonts(container, 5000);
        const pageSizesCss = applyPageSizes(container);

        return {
            pageCount: container.querySelectorAll('.pf').length,
            totalUrls: embedInfo.totalUrls,
            embeddedCount: embedInfo.embeddedCount,
            failedUrls: embedInfo.failedUrls,
            pageSizesCss: pageSizesCss,
        };
    };

    state.setImageDataUris = async function (dataUriMap) {
        const overlay = document.getElementById('sh-dl-overlay');
        if (!overlay || !dataUriMap) return 0;
        let replaced = 0;
        overlay.querySelectorAll('img').forEach(function (img) {
            const s = img.getAttribute('src') || '';
            if (dataUriMap[s]) {
                img.setAttribute('src', dataUriMap[s]);
                img.removeAttribute('srcset');
                replaced++;
            }
        });
        await waitForImagesAndFonts(overlay, 3000);
        const container = overlay.querySelector('.sh-dl-pages > .p2hv');
        if (container) applyPageSizes(container);
        return replaced;
    };

    state.closeOverlay = function () {
        const overlay = document.getElementById('sh-dl-overlay');
        if (overlay) overlay.remove();
        const sizes = document.getElementById('sh-dl-page-size');
        if (sizes) sizes.remove();
        document.body.classList.remove('sh-dl-open');
        document.documentElement.classList.remove('sh-dl-open');
    };

    window.__StuDL = state;
})();
