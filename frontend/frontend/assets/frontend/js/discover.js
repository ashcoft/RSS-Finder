(function ($) {
    'use strict';

    $(function () {
        var $form = $('form.rss-search-form').first();
        if (!$form.length) {
            return;
        }
        var $submit = $form.find('input[type="submit"]');

        var $input = $('input[name="url"]').first();
        var $status = $('#feed-finder-status');
        var $results = $('#feed-finder-results');
        var $overlay = $('#feed-preview-overlay');
        var $panel = $('#feed-preview-panel');
        var $panelTitle = $('#feed-preview-heading');
        var $panelBody = $('#feed-preview-body');
        var $panelFull = $('#feed-preview-full');
        var $panelCopy = $('#feed-preview-copy');
        var $toast = $('#feed-finder-toast');

        var running = false;
        var currentFeedUrl = '';
        var lastTrigger = null;
        var toastTimer = null;
        var previewRequest = null;
        var previewSeq = 0;
        var sourceFavicon = '';

        function el(tag) {
            return $(document.createElement(tag));
        }

        function showToast(message) {
            $toast.text(message).addClass('is-visible');
            window.clearTimeout(toastTimer);
            toastTimer = window.setTimeout(function () {
                $toast.removeClass('is-visible');
            }, 2200);
        }

        function copyText(text) {
            function fallback() {
                var $area = el('textarea').val(text).appendTo('body').select();
                try {
                    document.execCommand('copy');
                    showToast('Copied to clipboard!');
                } catch (ignore) {
                    showToast('Could not copy the URL.');
                }
                $area.remove();
            }

            if (navigator.clipboard && navigator.clipboard.writeText) {
                navigator.clipboard.writeText(text).then(function () {
                    showToast('Copied to clipboard!');
                }, fallback);
            } else {
                fallback();
            }
        }

        // Feed content is untrusted: only http(s) destinations become links or images.
        function safeUrl(value) {
            if (!value) {
                return '';
            }
            try {
                var parsed = new URL(value, window.location.href);
                return (parsed.protocol === 'http:' || parsed.protocol === 'https:') ? parsed.href : '';
            } catch (ignore) {
                return '';
            }
        }

        var FALLBACK_FAVICON = '/static/frontend/images/rss-640.png';

        function faviconUrl(value) {
            try {
                var host = new URL(value, window.location.href).hostname;
                return host
                    ? 'https://icons.duckduckgo.com/ip3/' + encodeURIComponent(host) + '.ico'
                    : '';
            } catch (ignore) {
                return '';
            }
        }

        function useFallbackIcon(image) {
            if (image.src.indexOf('rss-640') === -1) {
                image.src = FALLBACK_FAVICON;
            }
        }

        function formatDate(value) {
            if (!value) {
                return '';
            }
            var date = new Date(value);
            return isNaN(date.getTime()) ? value : date.toLocaleString();
        }

        function renderPreview(data) {
            $panelBody.empty();
            var items = (data && data.items) || [];
            if (!items.length) {
                el('p').addClass('muted').text('No items in this feed.').appendTo($panelBody);
                return;
            }

            $.each(items, function (_index, item) {
                var $article = el('article').addClass('feed-preview-item');
                var $title = el('h4').addClass('feed-preview-item-title');

                var href = safeUrl(item.link);
                if (href) {
                    el('a').attr({
                        href: href,
                        target: '_blank',
                        rel: 'noopener noreferrer'
                    }).text(item.title || href).appendTo($title);
                } else {
                    $title.text(item.title || '(untitled)');
                }
                $article.append($title);

                if (item.date) {
                    el('div').addClass('feed-preview-meta')
                        .text(formatDate(item.date)).appendTo($article);
                }

                var image = safeUrl(item.image);
                if (image) {
                    el('img').addClass('feed-preview-image').attr({
                        src: image,
                        alt: '',
                        loading: 'lazy'
                    }).appendTo($article);
                }

                if (item.summary_text || item.summary) {
                    el('div').addClass('feed-preview-summary')
                        .text(item.summary_text || item.summary)
                        .appendTo($article);
                }

                $article.appendTo($panelBody);
            });
        }

        function openPreview(feed, trigger) {
            var sequence = ++previewSeq;
            if (previewRequest) {
                previewRequest.abort();
                previewRequest = null;
            }

            currentFeedUrl = feed.url;
            lastTrigger = trigger || null;
            $panelTitle.text(feed.title || feed.url);
            var favicon = document.getElementById('feed-preview-favicon');
            if (favicon) {
                favicon.onerror = function () {
                    useFallbackIcon(this);
                };
                favicon.src = sourceFavicon || faviconUrl(feed.url) || FALLBACK_FAVICON;
            }
            $panelFull.attr('href', '/read?url=' + encodeURIComponent(feed.url) + '&format=html');
            $panelBody.empty().append(el('p').addClass('muted').text('Loading feed…'));

            $overlay.addClass('is-open').attr('aria-hidden', 'false');
            $panel.addClass('is-open').attr('aria-hidden', 'false');
            $('body').addClass('feed-preview-open');
            $('#feed-preview-close').trigger('focus');

            previewRequest = $.ajax({
                url: '/api/feed-preview',
                data: {url: feed.url},
                dataType: 'json'
            }).done(function (data) {
                if (sequence !== previewSeq) {
                    return;
                }
                if (data && data.title && !feed.title) {
                    $panelTitle.text(data.title);
                }
                renderPreview(data);
            }).fail(function (xhr) {
                if (sequence !== previewSeq || xhr.statusText === 'abort') {
                    return;
                }
                var message = 'Could not load this feed.';
                try {
                    message = JSON.parse(xhr.responseText).error || message;
                } catch (ignore) {
                    // keep the generic message
                }
                $panelBody.empty().append(el('p').addClass('muted').text(message));
            }).always(function () {
                if (sequence === previewSeq) {
                    previewRequest = null;
                }
            });
        }

        function closePreview() {
            previewSeq += 1;
            if (previewRequest) {
                previewRequest.abort();
                previewRequest = null;
            }
            $panel.removeClass('is-open').attr('aria-hidden', 'true');
            $overlay.removeClass('is-open').attr('aria-hidden', 'true');
            $('body').removeClass('feed-preview-open');
            currentFeedUrl = '';
            if (lastTrigger) {
                lastTrigger.focus();
                lastTrigger = null;
            }
        }

        function panelFocusables() {
            return $panel.find('a[href], button:not([disabled]), [tabindex]:not([tabindex="-1"])')
                .filter(':visible');
        }

        function normalizeUrl(value) {
            var url = $.trim(value || '');
            if (!url) {
                return '';
            }
            if (!/^[a-z][a-z0-9+.-]*:(?!\d)/i.test(url)) {
                url = 'https://' + url;
            }
            var match = url.match(/^([a-z][a-z0-9+.-]*):\/\/([^/?#]*)([\s\S]*)$/i);
            if (!match || !/^https?$/i.test(match[1])) {
                return '';
            }
            var authority = match[2];
            var at = authority.lastIndexOf('@');
            var userinfo = at >= 0 ? authority.slice(0, at + 1) : '';
            var hostport = at >= 0 ? authority.slice(at + 1) : authority;
            return match[1].toLowerCase() + '://' + userinfo +
                hostport.toLowerCase() + match[3];
        }

        function openFeedBuilder(url) {
            var setupUrl = $form.data('setup-url') || '/setup';
            var target = normalizeUrl(url);
            if (!target) {
                setStatus('Enter a page URL first.');
                return;
            }
            window.location.assign(setupUrl + '?url=' + encodeURIComponent(target));
        }

        function ownFeedButton(url, label) {
            return el('button').attr('type', 'button')
                .addClass('rss-action rss-action-outline create-rss-trigger')
                .text(label)
                .data('url', url);
        }

        // A site that publishes a feed is not always the one you want to follow,
        // so the builder stays one click away from a successful search.
        function renderOwnFeedRow(sourceUrl) {
            var $row = el('li').addClass('feed-result-create');
            $row.append(ownFeedButton(sourceUrl, 'create your own feed'));
            $results.append($row);
        }

        function renderNoFeed(url, message) {
            $results.empty();
            var $row = el('li').addClass('feed-result-empty');
            el('p').addClass('feed-result-empty-text')
                .text(message || "Website doesn't have an RSS feed.")
                .appendTo($row);
            $row.append(ownFeedButton(url, 'Create your own feed'));
            $results.append($row);
        }

        function rememberQuery(url) {
            // Gunicorn rejects a request line over ~4 KB, so a very long target
            // must not land in the address bar where a reload would fail.
            var query = '?q=' + encodeURIComponent(url);
            if (query.length > 2000) {
                return;
            }
            if (window.history && window.history.replaceState) {
                window.history.replaceState(null, '', query);
            }
        }

        function renderResults(feeds, sourceUrl) {
            $results.empty();
            sourceFavicon = faviconUrl(sourceUrl);
            if (!feeds.length) {
                return;
            }

            setStatus('Found ' + feeds.length + ' RSS feed' + (feeds.length === 1 ? '' : 's'));
            var seen = {};

            $.each(feeds, function (_index, feed) {
                if (!feed || !feed.url || seen[feed.url]) {
                    return;
                }
                seen[feed.url] = true;

                var $item = el('li').addClass('feed-result');
                var $icon = el('img').addClass('feed-result-favicon').attr({
                    src: sourceFavicon || faviconUrl(feed.url) || FALLBACK_FAVICON,
                    alt: '',
                    width: 38,
                    height: 38,
                    loading: 'lazy',
                    referrerpolicy: 'no-referrer'
                });
                $icon[0].onerror = function () {
                    useFallbackIcon(this);
                };
                $item.append($icon);

                var $main = el('div').addClass('feed-result-main');
                var $head = el('div').addClass('feed-result-head');
                el('a').addClass('feed-result-title').attr({
                    href: feed.url,
                    target: '_blank',
                    rel: 'noopener'
                }).text(feed.title || feed.url).appendTo($head);
                $main.append($head);
                el('div').addClass('feed-result-url').text(feed.url).appendTo($main);
                $item.append($main);

                var $actions = el('div').addClass('feed-result-actions');
                el('button').attr('type', 'button')
                    .addClass('rss-action rss-action-outline feed-preview-trigger')
                    .text('Preview')
                    .data('feed', feed)
                    .appendTo($actions);
                el('a').addClass('rss-action rss-action-primary').attr({
                    href: feed.url,
                    target: '_blank',
                    rel: 'noopener'
                }).text('Open').appendTo($actions);
                el('button').attr('type', 'button')
                    .addClass('rss-action rss-action-muted feed-copy-trigger')
                    .text('Copy')
                    .data('url', feed.url)
                    .appendTo($actions);
                $item.append($actions);
                $results.append($item);
            });

            // Searching a feed URL returns that feed as the only result; the
            // picker has nothing to read in an XML document, so no offer there.
            var queryIsTheFeed = feeds.length === 1 &&
                normalizeUrl(feeds[0].url) === normalizeUrl(sourceUrl);
            if (!queryIsTheFeed) {
                renderOwnFeedRow(sourceUrl);
            }
        }

        function captchaValue() {
            return $('input[name="cap-token"]').val() || '';
        }

        function resetCaptcha() {
            var widget = document.querySelector('cap-widget');
            if (widget && typeof widget.reset === 'function') {
                widget.reset();
                if (typeof widget.solve === 'function') {
                    var pending = widget.solve();
                    // The widget already surfaces failures through its error
                    // event; an unhandled rejection here would only be noise.
                    if (pending && typeof pending.catch === 'function') {
                        pending.catch(function () {});
                    }
                }
            }
        }

        function focusCaptcha() {
            var widget = document.querySelector('cap-widget');
            if (widget && widget.scrollIntoView) {
                widget.scrollIntoView({behavior: 'smooth', block: 'center'});
            }
        }

        function setStatus(message, loading) {
            $status.toggleClass('is-loading', Boolean(loading));
            if (loading) {
                var spinner = document.createElement('span');
                spinner.className = 'rss-spinner';
                spinner.setAttribute('aria-hidden', 'true');
                $status.empty().append(
                    spinner, document.createTextNode(' ' + message));
            } else {
                $status.text(message);
            }
        }

        function showSkeletons() {
            $results.empty();
            for (var i = 0; i < 3; i++) {
                var item = document.createElement('li');
                item.className = 'feed-result feed-result-skeleton';
                item.setAttribute('aria-hidden', 'true');

                var favicon = document.createElement('span');
                favicon.className = 'skeleton-favicon';

                var lines = document.createElement('span');
                lines.className = 'skeleton-lines';
                var line = document.createElement('span');
                line.className = 'skeleton-line';
                var shortLine = document.createElement('span');
                shortLine.className = 'skeleton-line short';
                lines.appendChild(line);
                lines.appendChild(shortLine);

                item.appendChild(favicon);
                item.appendChild(lines);
                $results.append(item);
            }
        }

        function runDiscovery(url, scrollToResults) {
            url = normalizeUrl(url);
            if (!url) {
                setStatus('Enter a page URL first.');
                return;
            }
            $input.val(url);
            if (running) {
                return;
            }
            var captcha = captchaValue();
            if (!captcha) {
                setStatus('Complete the verification first.');
                focusCaptcha();
                return;
            }

            running = true;
            $submit.prop('disabled', true);
            setStatus('Looking for feeds…', true);
            showSkeletons();
            $results.attr('aria-busy', 'true');

            $.ajax({
                url: '/discover',
                method: 'POST',
                data: {
                    url: url,
                    captcha: captcha,
                    csrfmiddlewaretoken: $('input[name="csrfmiddlewaretoken"]').val()
                },
                dataType: 'json'
            }).done(function (data) {
                var feeds = (data && data.feeds) || [];
                if (!feeds.length) {
                    setStatus('');
                    renderNoFeed(url);
                    rememberQuery(url);
                    return;
                }
                renderResults(feeds, url);
                rememberQuery(url);
                if (scrollToResults) {
                    var top = $('.rss-finder-hero').offset().top - 20;
                    $('html, body').animate({scrollTop: top}, 300);
                }
            }).fail(function (xhr) {
                var message = 'Feed discovery failed.';
                var captchaFailed = false;
                try {
                    var parsed = JSON.parse(xhr.responseText);
                    message = parsed.error || message;
                    captchaFailed = Boolean(parsed.captcha);
                } catch (ignore) {
                    // keep the generic message
                }
                if (xhr.status === 400) {
                    setStatus(message);
                    if (captchaFailed) {
                        focusCaptcha();
                    }
                    return;
                }
                // The server's own words, not the no-feed sentence: a 5xx or a
                // dropped connection says nothing about the site's feeds, and
                // the builder may still read the page.
                setStatus('');
                renderNoFeed(url, message);
                rememberQuery(url);
            }).always(function () {
                running = false;
                $submit.prop('disabled', false);
                $results.find('.feed-result-skeleton').remove();
                $results.attr('aria-busy', 'false');
                resetCaptcha();
            });
        }

        $form.on('submit', function (event) {
            event.preventDefault();
            runDiscovery($input.val(), false);
        });

        $results.on('click', '.create-rss-trigger', function () {
            openFeedBuilder($(this).data('url') || $input.val());
        });

        $results.on('click', '.feed-preview-trigger', function () {
            openPreview($(this).data('feed'), this);
        });

        $results.on('click', '.feed-copy-trigger', function () {
            copyText($(this).data('url'));
        });

        $('#feed-preview-close, #feed-preview-overlay').on('click', closePreview);

        $panelCopy.on('click', function () {
            if (currentFeedUrl) {
                copyText(currentFeedUrl);
            }
        });

        $(document).on('keydown', function (event) {
            if (!$panel.hasClass('is-open')) {
                return;
            }
            if (event.key === 'Escape') {
                closePreview();
                return;
            }
            if (event.key !== 'Tab') {
                return;
            }
            var $focusable = panelFocusables();
            if (!$focusable.length) {
                return;
            }
            var first = $focusable[0];
            var last = $focusable[$focusable.length - 1];
            if (event.shiftKey && document.activeElement === first) {
                event.preventDefault();
                last.focus();
            } else if (!event.shiftKey && document.activeElement === last) {
                event.preventDefault();
                first.focus();
            }
        });

        // The token stays empty until the widget finishes, so it cannot tell an
        // idle widget from one that is already solving; track that separately.
        var capSolving = false;
        var capWidget = document.querySelector('cap-widget');
        if (capWidget) {
            capWidget.addEventListener('progress', function () {
                capSolving = true;
            });
            capWidget.addEventListener('solve', function () {
                capSolving = false;
            });
            capWidget.addEventListener('error', function () {
                capSolving = false;
            });
        }

        // Cap issues a challenge when the page loads and drops it after fifteen
        // minutes, so the first click on a tab that sat idle fails with an
        // expired challenge and leaves the widget in its error state. Ask for
        // a fresh challenge in place; the click the user just made is enough.
        var capRecoveries = 0;
        var lastCapRecovery = 0;
        var capRecoveryTimer = null;

        function cancelRecovery() {
            if (capRecoveryTimer) {
                window.clearTimeout(capRecoveryTimer);
                capRecoveryTimer = null;
            }
        }

        document.addEventListener('error', function (event) {
            var detail = event && event.detail;
            if (!detail || !detail.isCap) {
                return;
            }
            // The newest error owns the widget: a pending retry from an older
            // one would reset it and wipe the message just shown.
            cancelRecovery();
            // Only a challenge that went stale is worth a retry: a wrong
            // solution or a blocked endpoint keeps its message on screen.
            if (!/expired/i.test(String(detail.message || ''))) {
                return;
            }
            if (captchaValue() || capRecoveries >= 3) {
                return;
            }
            if (Date.now() - lastCapRecovery < 10000) {
                return;
            }
            capRecoveryTimer = window.setTimeout(function () {
                capRecoveryTimer = null;
                // Solved, or a manual retry is already running: leave it alone.
                if (captchaValue() || capSolving) {
                    return;
                }
                // Count the attempt only when it actually runs, so a recovery
                // cancelled by a newer error does not eat the budget.
                capRecoveries += 1;
                lastCapRecovery = Date.now();
                resetCaptcha();
            }, 400);
        });

        var params = new URLSearchParams(window.location.search);
        var query = params.get('q');
        if (query) {
            $input.val(query);
            setStatus('Complete the verification, then press Find RSS.');
            focusCaptcha();
        }
    });
})(jQuery);
