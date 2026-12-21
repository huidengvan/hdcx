

import React from 'react';
import toast from 'react-hot-toast';


const userConfirmedDetails = new WeakSet();

export const getTargetNode = (target) => {
    if (typeof document === 'undefined') return null;
    return document.getElementById(target);
};

export const getSecretDharmaWarning = (details) => {
    if (!details) return null;

    let el = details.previousElementSibling;
    let count = 0;
    while (el && count < 6) {
        const isAdmonition =
            el.classList?.contains('theme-admonition') ||
            el.classList?.contains('alert') ||
            /theme-admonition|alert--warning/.test(el.className || '');

        const targetAlert = isAdmonition
            ? el
            : el.querySelector?.('.theme-admonition, .alert, [class*="theme-admonition"]');

        if (targetAlert) {
            const fullText = (targetAlert.innerText || targetAlert.textContent || '').trim();
            if (
                fullText.includes('密法') ||
                fullText.includes('灌顶') ||
                fullText.includes('密宗') ||
                fullText.includes('请勿阅读') ||
                fullText.includes('警告')
            ) {
                const headingEl = targetAlert.querySelector('[class*="admonitionHeading"], .alert__title, h5');
                const contentEl = targetAlert.querySelector('[class*="admonitionContent"], .alert__content');

                const title = headingEl ? headingEl.innerText.trim() : '密法警告';
                let text = contentEl ? contentEl.innerText.trim() : '';

                if (!text) {
                    text = fullText.replace(title, '').trim();
                }

                return {
                    element: targetAlert,
                    title: title || '密法警告',
                    text: text || '须得受过密法灌顶，方能阅读此文'
                };
            }
        }

        if (el.tagName === 'DETAILS') {
            break;
        }

        el = el.previousElementSibling;
        count++;
    }

    return null;
};

export const openDetails = (details) => {
    if (!details) return;

    const isCollapsed = details.getAttribute('data-collapsed') === 'true' || !details.open;
    if (isCollapsed) {
        const summary = details.querySelector('summary');
        if (summary) {
            summary.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true }));
        }
    }

    details.open = true;
    details.setAttribute('open', '');

    const content = details.querySelector('[class*="collapsibleContent"]');
    if (content && content.parentElement) {
        content.parentElement.style.setProperty('display', 'block', 'important');
        content.parentElement.style.setProperty('height', 'auto', 'important');
        content.parentElement.style.setProperty('overflow', 'visible', 'important');
    }
};

export const closeDetails = (details) => {
    if (!details) return;

    const isOpen = details.getAttribute('data-collapsed') === 'false' || details.open;
    if (isOpen) {
        const summary = details.querySelector('summary');
        if (summary) {
            summary.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true }));
        }
    }

    details.open = false;
    details.removeAttribute('open');
};

let activeHighlightNode = null;
let activeHighlightTimer = null;
let activeHighlightCleanupTimer = null;

export const highlightParagraph = (targetNode, duration = 2500) => {
    if (!targetNode) return;

    if (activeHighlightNode && activeHighlightNode !== targetNode) {
        activeHighlightNode.style.backgroundColor = '';
        activeHighlightNode.style.boxShadow = '';
        activeHighlightNode.style.borderLeft = '';
        activeHighlightNode.style.transition = '';
    }
    if (activeHighlightTimer) clearTimeout(activeHighlightTimer);
    if (activeHighlightCleanupTimer) clearTimeout(activeHighlightCleanupTimer);

    activeHighlightNode = targetNode;

    // 使用 inset box-shadow 替代 borderLeft，完全不改变元素盒模型尺寸与排版流，文字绝不发生任何位移与折行变动
    targetNode.style.boxShadow = 'inset 3px 0 0 #2e8555';
    targetNode.style.backgroundColor = 'rgba(46, 133, 85, 0.2)';
    targetNode.style.transition = 'background-color 0.5s ease, box-shadow 0.5s ease';

    activeHighlightTimer = setTimeout(() => {
        targetNode.style.backgroundColor = '';
        targetNode.style.boxShadow = 'none';
        activeHighlightCleanupTimer = setTimeout(() => {
            if (activeHighlightNode === targetNode) {
                targetNode.style.boxShadow = '';
                targetNode.style.borderLeft = '';
                targetNode.style.transition = '';
                activeHighlightNode = null;
            }
        }, 500);
    }, duration);
};

let activeRangeNodes = [];
let activeRangeTimer = null;

// 高亮 p(start+1) ~ p(end)，与 locateParagraph 对 p(start) 的高亮配合，用于 AI 搜索结果的多段命中
export const highlightParagraphRange = (start, end, duration = 2500, retryCount = 0) => {
    if (typeof document === 'undefined' || !(end > start)) return;
    const startNode = getTargetNode(`p${start}`);
    if (!startNode) {
        if (retryCount < 8) setTimeout(() => highlightParagraphRange(start, end, duration, retryCount + 1), 100);
        return;
    }
    // 位于需确认的密法折叠内容中时不提前高亮
    const details = startNode.closest('details');
    if (details && getSecretDharmaWarning(details) && !userConfirmedDetails.has(details)) return;

    if (activeRangeTimer) clearTimeout(activeRangeTimer);
    activeRangeNodes.forEach((n) => {
        n.style.backgroundColor = '';
        n.style.boxShadow = '';
    });
    activeRangeNodes = [];
    for (let i = start + 1; i <= end; i++) {
        const node = getTargetNode(`p${i}`);
        if (!node) continue;
        node.style.boxShadow = 'inset 3px 0 0 #2e8555';
        node.style.backgroundColor = 'rgba(46, 133, 85, 0.2)';
        node.style.transition = 'background-color 0.5s ease, box-shadow 0.5s ease';
        activeRangeNodes.push(node);
    }
    activeRangeTimer = setTimeout(() => {
        activeRangeNodes.forEach((n) => {
            n.style.backgroundColor = '';
            n.style.boxShadow = '';
        });
        activeRangeNodes = [];
    }, duration);
};

let activeLocateCleanup = null;
const LOCATE_SCROLL_KEYS = new Set(['ArrowUp', 'ArrowDown', 'PageUp', 'PageDown', 'Home', 'End', ' ']);

export const scrollToTarget = (targetNode, scrollBlock, options = {}) => {
    if (!targetNode) return;
    const { behavior = 'smooth', highlight = true } = options;
    const isHeading = /^H[1-6]$/.test(targetNode.tagName);
    const block = scrollBlock || (isHeading ? 'start' : (sessionStorage.getItem('scrollBlock') || 'center'));
    targetNode.scrollIntoView({ block, behavior });
    if (highlight) {
        highlightParagraph(targetNode, 2500);
    }
};

export const showSecretDharmaPrompt = ({ warning, details, targetNode, scrollBlock }) => {
    if (warning.element) {
        warning.element.scrollIntoView({ block: 'center', behavior: 'smooth' });
    }

    const isDark = typeof document !== 'undefined' && document.documentElement.getAttribute('data-theme') === 'dark';

    toast.custom(
        (t) => (
            <div
                style={{
                    maxWidth: '92vw',
                    width: '420px',
                    backgroundColor: isDark ? '#242526' : '#ffffff',
                    borderRadius: '12px',
                    boxShadow: '0 20px 25px -5px rgba(0, 0, 0, 0.2), 0 10px 10px -5px rgba(0, 0, 0, 0.08)',
                    border: isDark ? '1px solid #4d3d1a' : '1px solid #fed7aa',
                    overflow: 'hidden',
                    pointerEvents: 'auto',
                    fontFamily: 'inherit',
                    animation: t.visible ? 'scaleIn 0.2s ease-out' : 'scaleOut 0.2s ease-in',
                    zIndex: 99999,
                }}
            >
                <div
                    style={{
                        backgroundColor: isDark ? '#332b1a' : '#fffbeb',
                        padding: '12px 16px',
                        display: 'flex',
                        alignItems: 'center',
                        gap: '8px',
                        borderBottom: isDark ? '1px solid #4d3d1a' : '1px solid #fef3c7',
                    }}
                >
                    <span style={{ fontSize: '18px', lineHeight: 1 }}>⚠️</span>
                    <strong style={{ color: isDark ? '#fbbf24' : '#92400e', fontSize: '15px' }}>
                        {warning.title}
                    </strong>
                </div>
                <div
                    style={{
                        padding: '16px',
                        color: isDark ? '#e5e7eb' : '#374151',
                        fontSize: '14.5px',
                        lineHeight: '1.6',
                        whiteSpace: 'pre-wrap',
                    }}
                >
                    {warning.text}
                </div>
                <div
                    style={{
                        padding: '10px 16px 14px',
                        display: 'flex',
                        justifyContent: 'flex-end',
                        gap: '10px',
                        backgroundColor: isDark ? '#1a1b1c' : '#f9fafb',
                        borderTop: isDark ? '1px solid #333' : '1px solid #f3f4f6',
                    }}
                >
                    <button
                        type="button"
                        onClick={() => toast.dismiss(t.id)}
                        style={{
                            padding: '6px 14px',
                            borderRadius: '6px',
                            border: isDark ? '1px solid #4b5563' : '1px solid #d1d5db',
                            backgroundColor: isDark ? '#2f3032' : '#ffffff',
                            color: isDark ? '#d1d5db' : '#4b5563',
                            fontSize: '13px',
                            cursor: 'pointer',
                        }}
                    >
                        取消
                    </button>
                    <button
                        type="button"
                        onClick={() => {
                            toast.dismiss(t.id);
                            userConfirmedDetails.add(details);
                            openDetails(details);
                            requestAnimationFrame(() => {
                                scrollToTarget(targetNode, scrollBlock);
                            });
                            setTimeout(() => {
                                scrollToTarget(targetNode, scrollBlock);
                            }, 120);
                            setTimeout(() => {
                                scrollToTarget(targetNode, scrollBlock);
                            }, 350);
                        }}
                        style={{
                            padding: '6px 16px',
                            borderRadius: '6px',
                            border: 'none',
                            backgroundColor: '#2e8555',
                            color: '#ffffff',
                            fontSize: '13px',
                            fontWeight: '600',
                            cursor: 'pointer',
                            boxShadow: '0 2px 4px rgba(46, 133, 85, 0.25)',
                        }}
                    >
                        确定打开
                    </button>
                </div>
            </div>
        ),
        { id: 'secret-dharma-confirm', duration: Infinity }
    );
};

export const locateParagraph = (currentPara, retryCount = 0, options = {}) => {
    if (typeof window === 'undefined' || !currentPara) return undefined;
    if (retryCount === 0 && activeLocateCleanup) {
        activeLocateCleanup();
        activeLocateCleanup = null;
    }
    if (/^\d+$/.test(currentPara)) { currentPara = `p${currentPara}`; }

    const { behavior = 'smooth', realign = false } = options;

    let cancelled = false;
    let retryTimer = null;
    let realignTimer = null;
    let expireTimer = null;
    let listenersAttached = false;

    const cleanup = () => {
        if (cancelled) return;
        cancelled = true;
        if (retryTimer) {
            clearTimeout(retryTimer);
            retryTimer = null;
        }
        if (realignTimer) {
            clearTimeout(realignTimer);
            realignTimer = null;
        }
        if (expireTimer) {
            clearTimeout(expireTimer);
            expireTimer = null;
        }
        if (listenersAttached) {
            window.removeEventListener('wheel', onUserInteract);
            window.removeEventListener('touchstart', onUserInteract);
            window.removeEventListener('pointerdown', onUserInteract);
            window.removeEventListener('keydown', onUserKeyDown);
            listenersAttached = false;
        }
        if (activeLocateCleanup === cleanup) {
            activeLocateCleanup = null;
        }
    };

    const onUserInteract = () => {
        cleanup();
    };

    const onUserKeyDown = (e) => {
        if (LOCATE_SCROLL_KEYS.has(e.key)) {
            cleanup();
        }
    };

    activeLocateCleanup = cleanup;

    const targetNode = getTargetNode(currentPara);
    if (!targetNode) {
        if (retryCount < 8) {
            retryTimer = setTimeout(() => {
                if (cancelled) return;
                if (activeLocateCleanup === cleanup) {
                    activeLocateCleanup = null;
                }
                locateParagraph(currentPara, retryCount + 1, options);
            }, 100);
        } else {
            cleanup();
        }
        return cleanup;
    }

    const isHeading = /^H[1-6]$/.test(targetNode.tagName);
    const scrollBlock = isHeading ? undefined : sessionStorage.getItem('scrollBlock');
    const details = targetNode.tagName === 'DETAILS' ? targetNode : targetNode.closest('details');

    if (details) {
        const warning = getSecretDharmaWarning(details);

        if (warning && !userConfirmedDetails.has(details)) {
            closeDetails(details);
            showSecretDharmaPrompt({ warning, details, targetNode, scrollBlock });
            cleanup();
            return undefined;
        }

        if (!details.open || details.getAttribute('data-collapsed') === 'true') {
            openDetails(details);
        }
    }

    scrollToTarget(targetNode, scrollBlock, { behavior, highlight: true });

    if (realign) {
        const expectedBlock = scrollBlock || (isHeading ? 'start' : 'center');

        const realignIfNeeded = () => {
            if (cancelled || !targetNode.isConnected) return;
            const rect = targetNode.getBoundingClientRect();
            const drifted = expectedBlock === 'start'
                ? (rect.top < 0 || rect.top > 180)
                : (rect.top < 0 || rect.bottom > window.innerHeight);
            if (drifted) {
                scrollToTarget(targetNode, scrollBlock, { behavior: 'auto', highlight: false });
            }
        };

        listenersAttached = true;
        window.addEventListener('wheel', onUserInteract, { passive: true });
        window.addEventListener('touchstart', onUserInteract, { passive: true });
        window.addEventListener('pointerdown', onUserInteract, { passive: true });
        window.addEventListener('keydown', onUserKeyDown, { passive: true });

        realignTimer = setTimeout(realignIfNeeded, 150);
        if (document.fonts && document.fonts.ready && typeof document.fonts.ready.then === 'function') {
            document.fonts.ready.then(realignIfNeeded);
        }
        expireTimer = setTimeout(cleanup, 3000);
        return cleanup;
    }

    cleanup();
    return undefined;
};

export const parseTime = (timeString) => {
    if (!timeString) return timeString

    if (timeString?.split(':').length == 1) {
        return parseInt(timeString)
    }

    if (timeString?.split(':').length == 2) {
        timeString = '00:' + timeString
    }
    const parts = timeString?.split(':');
    const hours = parseInt(parts[0], 10);
    const minutes = parseInt(parts[1], 10);
    const seconds = parseFloat(parts[2]?.replace(',', '.'));
    return hours * 3600 + minutes * 60 + (seconds || 0);
};


export const parseSubtitles = (data) => {
    if (!data) return [];

    const subtitlesArray = [];
    const subtitleLines = data.trim().split(/\r?\n\r?\n/);

    subtitleLines.forEach((line) => {
        const parts = line.trim().split(/\r?\n/);
        const time = parts[1]?.split(' --> ');
        // 跳过缺少时间行的残缺字幕块，避免单个坏块导致整份字幕解析失败
        if (!time || time.length < 2) return;
        const timeStart = time[0].trim();
        const timeEnd = time[1].trim();

        subtitlesArray.push({
            index: parts[0],
            startTime: timeStart,
            endTime: timeEnd,
            // 预先换算成秒，播放时匹配当前字幕无需反复解析时间字符串
            startSec: parseTime(timeStart),
            endSec: parseTime(timeEnd),
            text: parts.slice(2).join('\n'),
        });
    });

    return subtitlesArray;
};


export const fetchText = async (suburl) => {
    try {
        const response = await fetch(suburl);
        if (!response.ok) {
            throw new Error('Network response was not ok');
        }
        const data = await response.text();
        if (!data.includes('failed')) {
            return data;
        }
        return ''
    } catch (e) {
        console.error(e);
    }
};
