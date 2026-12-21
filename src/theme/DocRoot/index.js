import React, { useEffect, useState, useCallback, useRef } from 'react';
import { useLocation } from '@docusaurus/router';
import DocRoot from '@theme-original/DocRoot';
import { locateParagraph, highlightParagraph, highlightParagraphRange } from '@site/src/utils';
import useLocalStorageState from 'use-local-storage-state';
import ReaderToolbar from '../../components/ReaderToolbar';
import LineJump, { findLine, highlightLine, LINE_PAGE_GAP } from '../../components/LineJump';

const DEFAULT_ARTICLE_COL_CLASS =
  'col docItemCol_node_modules-@docusaurus-theme-classic-lib-theme-DocItem-Layout-styles-module';

// 支持 ?wide、?wide=1、?wide=true；显式 ?wide=0 / false / no / off 时不启用
const isWideParam = (search) => {
  const v = new URLSearchParams(search).get('wide');
  return v !== null && !/^(0|false|no|off)$/i.test(v);
};

const decodeHash = (rawHash) => {
  if (!rawHash || rawHash.length <= 1) return '';
  const raw = rawHash.slice(1);
  try {
    return decodeURIComponent(raw);
  } catch (e) {
    return decodeURI(raw);
  }
};

export default function DocRootWrapper(props) {
  const location = useLocation();

  const [fontSize, setFontSize] = useLocalStorageState('readerFontSize', { defaultValue: 16 });
  const fontSizeRef = useRef(fontSize);
  fontSizeRef.current = fontSize;
  const [isWidescreen, setIsWidescreen] = useState(false);
  const isWidescreenRef = useRef(isWidescreen);
  isWidescreenRef.current = isWidescreen;
  const articleColClassRef = useRef('');
  const appliedWideKeyRef = useRef('');

  // 获取视口内当前正在阅读的段落及距离视口顶部的偏移
  const getVisibleParagraph = useCallback(() => {
    if (typeof document === 'undefined') return null;
    const article = document.querySelector('article');
    if (!article) return null;
    const paras = Array.from(article.querySelectorAll('p[id], p, h1, h2, h3, h4'));
    if (!paras.length) return null;

    const headerOffset = 75; // 顶部导航栏高度 (~60px) + 间距

    // 1. 如果有段落正好对齐在阅读参考线顶部（rect.top 在 headerOffset ± 25px 之间）
    for (const p of paras) {
      const rect = p.getBoundingClientRect();
      if (Math.abs(rect.top - headerOffset) <= 25) {
        return { el: p, top: rect.top };
      }
    }

    // 2. 寻找跨越阅读参考线且有实质文字可见的段落（下方可见高度 > 30px，避免仅剩数像素底边距的已滚出段落）
    for (const p of paras) {
      const rect = p.getBoundingClientRect();
      if (rect.top < headerOffset && rect.bottom > headerOffset + 30) {
        return { el: p, top: rect.top };
      }
    }

    // 3. 寻找参考线下方视口内的第一个段落
    for (const p of paras) {
      const rect = p.getBoundingClientRect();
      if (rect.top >= headerOffset && rect.top <= window.innerHeight * 0.6) {
        return { el: p, top: rect.top };
      }
    }

    // 4. 点检测回退
    const elAtPoint = document.elementFromPoint(window.innerWidth / 2, headerOffset + 30);
    const pClosest = elAtPoint?.closest('p, h1, h2, h3, h4');
    if (pClosest) {
      return { el: pClosest, top: pClosest.getBoundingClientRect().top };
    }

    return { el: paras[0], top: headerOffset };
  }, []);

  // 获取当前视口底部即将翻到下一页顶部的段落
  const getBottomParagraph = useCallback(() => {
    if (typeof document === 'undefined') return null;
    const article = document.querySelector('article');
    if (!article) return null;
    const paras = Array.from(article.querySelectorAll('p[id], p, h1, h2, h3, h4'));
    if (!paras.length) return null;

    const headerOffset = 75;
    const bottomThreshold = window.innerHeight - 80;

    // 1. 优先寻找位于当前视口下半部分、且最接近底部边界的段落
    // 关键排查：过滤掉起始位置在当前视口顶部的段落（rect.top <= headerOffset + 80），
    // 杜绝大字号下一个超长段落占满全屏时，被误判为“底部段落”导致翻页后滚出视口上方仍被高亮。
    for (let i = paras.length - 1; i >= 0; i--) {
      const p = paras[i];
      const rect = p.getBoundingClientRect();
      if (rect.top > headerOffset + 80 && rect.top <= bottomThreshold) {
        return p;
      }
    }

    // 2. 如果视口内下半部没有新段落开始，寻找紧随视口底部边缘下方的第一个段落
    for (const p of paras) {
      const rect = p.getBoundingClientRect();
      if (rect.top > bottomThreshold && rect.top <= window.innerHeight + 100) {
        return p;
      }
    }

    return null;
  }, []);

  // 获取上一页即将翻到当前顶部位置的段落
  const getPrevPageParagraph = useCallback(() => {
    if (typeof document === 'undefined') return null;
    const article = document.querySelector('article');
    if (!article) return null;
    const paras = Array.from(article.querySelectorAll('p[id], p, h1, h2, h3, h4'));
    if (!paras.length) return null;

    const headerOffset = 75;
    const targetTop = headerOffset - (window.innerHeight - 100);
    let best = null;
    let minDiff = Infinity;
    for (const p of paras) {
      const rect = p.getBoundingClientRect();
      // 只考虑目前位于视口顶部上方的段落
      if (rect.top < headerOffset - 20) {
        const diff = Math.abs(rect.top - targetTop);
        if (diff < minDiff) {
          minDiff = diff;
          best = p;
        }
      }
    }
    return best;
  }, []);

  // 进入宽屏模式（preserveScroll 为 true 时用于 URL 参数自动进入，不抢占锚点/高亮滚动）
  const enterWidescreen = useCallback((options = {}) => {
    const { preserveScroll = false } = options;
    const articleCol = document.querySelector('article')?.parentElement?.parentElement;
    if (!articleCol) return false;
    const tocNode = document.querySelector('.theme-doc-toc-desktop');

    const visibleInfo = preserveScroll ? null : getVisibleParagraph();
    const targetEl = visibleInfo?.el;
    const initialTop = visibleInfo?.top || 75;

    if (articleCol.className) {
      articleColClassRef.current = articleCol.className;
    }
    if (tocNode) tocNode.style.display = 'none';
    articleCol.className = '';
    articleCol.style.fontSize = '';
    setIsWidescreen(true);

    // 备份当前字号，并将宽屏基准字号设为 24px（若原本已大于24px则保持），后续点击 A+ 可在其基础上继续递增
    try {
      const currentSize = fontSizeRef.current;
      sessionStorage.setItem('preWidescreenFontSize', String(currentSize));
      const enlargedSize = Math.max(currentSize, 24);
      setFontSize(enlargedSize);
      document.documentElement.style.setProperty('--reader-font-size', `${enlargedSize}px`);
      const article = document.querySelector('article');
      if (article && article.style.fontSize) article.style.fontSize = '';
      window.dispatchEvent(new CustomEvent('reader-fontsize-change', { detail: { size: enlargedSize } }));
    } catch (e) {}

    // 侧栏未折叠时才点击折叠按钮，避免重复触发反而展开
    const isSidebarHidden = Boolean(document.querySelector('[class*="docSidebarContainerHidden"]'));
    if (!isSidebarHidden) {
      const sidebarButton = document.querySelector('[class*="collapseSidebarButton"]');
      sidebarButton?.click();
    }

    if (!preserveScroll) {
      const restoreScroll = () => {
        if (targetEl && targetEl.isConnected) {
          const rect = targetEl.getBoundingClientRect();
          const idealTop = Math.max(65, Math.min(initialTop, 120));
          const diff = rect.top - idealTop;
          if (Math.abs(diff) > 2) {
            window.scrollBy(0, diff);
          }
        }
      };

      requestAnimationFrame(restoreScroll);
      setTimeout(restoreScroll, 60);
      setTimeout(restoreScroll, 160);
      setTimeout(() => {
        restoreScroll();
        if (targetEl) {
          highlightParagraph(targetEl, 2000);
        }
      }, 280);
    }
    return true;
  }, [setFontSize, getVisibleParagraph]);

  // 宽屏模式切换处理：精确定位当前段落，避免跳跃；字号在宽屏模式下无缝累加
  const handleWidescreen = useCallback(() => {
    const articleCol = document.querySelector('article')?.parentElement?.parentElement;
    if (!articleCol) return;
    const tocNode = document.querySelector('.theme-doc-toc-desktop');

    const enteringWidescreen = articleCol.className !== '';
    if (enteringWidescreen) {
      enterWidescreen({ preserveScroll: false });
      return;
    }

    // 1. 记录切换前正在阅读的段落位置
    const visibleInfo = getVisibleParagraph();
    const targetEl = visibleInfo?.el;
    const initialTop = visibleInfo?.top || 75;

    // 退出宽屏模式
    if (tocNode) tocNode.style.display = '';
    articleCol.className = articleColClassRef.current || DEFAULT_ARTICLE_COL_CLASS;
    articleCol.style.fontSize = '';
    setIsWidescreen(false);

    // 恢复进入宽屏前的字号
    try {
      const preSizeStr = sessionStorage.getItem('preWidescreenFontSize');
      const preSize = preSizeStr ? parseInt(preSizeStr, 10) : 16;
      setFontSize(preSize);
      document.documentElement.style.setProperty('--reader-font-size', `${preSize}px`);
      const article = document.querySelector('article');
      if (article && article.style.fontSize) article.style.fontSize = '';
      window.dispatchEvent(new CustomEvent('reader-fontsize-change', { detail: { size: preSize } }));
    } catch (e) {}

    const sidebarButton = document.querySelector('[class*="collapseSidebarButton"]');
    sidebarButton?.click();

    // 2. 动画与重排后精准校准阅读位置回到原段落
    const restoreScroll = () => {
      if (targetEl && targetEl.isConnected) {
        const rect = targetEl.getBoundingClientRect();
        const idealTop = Math.max(65, Math.min(initialTop, 120));
        const diff = rect.top - idealTop;
        if (Math.abs(diff) > 2) {
          window.scrollBy(0, diff);
        }
      }
    };

    requestAnimationFrame(restoreScroll);
    setTimeout(restoreScroll, 60);
    setTimeout(restoreScroll, 160);
    setTimeout(() => {
      restoreScroll();
      if (targetEl) {
        highlightParagraph(targetEl, 2000);
      }
    }, 280);
  }, [enterWidescreen, setFontSize, getVisibleParagraph]);


  // 键盘左右方向键翻页：精准翻到下一段或上一段并高亮提示
  const handleKeyDown = useCallback((event) => {
    // 忽略在输入框内的按键
    const activeEl = document.activeElement;
    if (
      activeEl &&
      (activeEl.tagName === 'INPUT' ||
        activeEl.tagName === 'TEXTAREA' ||
        activeEl.isContentEditable)
    ) {
      return;
    }

    // T 宽屏、L 段落号、+ / - / 0 字号等阅读快捷键由 ReaderToolbar 处理
    if (event.key === 'ArrowUp') {
      sessionStorage.setItem('scrollBlock', 'end');
    } else if (event.key === 'ArrowDown') {
      sessionStorage.setItem('scrollBlock', 'start');
    } else if (event.key === 'ArrowLeft') {
      // 往上翻一页：把当前顶部的那一行移到视口底部并高亮，标出与下一页的衔接处
      event.preventDefault();
      const content = document.querySelector('article .markdown');
      const navBottom = Math.max(0, document.querySelector('.navbar')?.getBoundingClientRect().bottom || 0);
      const topLine = content && findLine(content, navBottom + 2, window.innerHeight * 0.4);
      if (topLine) {
        highlightLine(content, topLine);
        window.scrollBy({ top: topLine.top + topLine.height + LINE_PAGE_GAP - window.innerHeight, behavior: 'smooth' });
        return;
      }

      // 回退：找不到正文行时按段落翻页
      const targetP = getPrevPageParagraph();
      const scrollDist = targetP ? targetP.getBoundingClientRect().top - 75 : (100 - window.innerHeight);
      const actualScroll = Math.abs(scrollDist) > 30 ? scrollDist : (100 - window.innerHeight);

      window.scrollBy({ top: actualScroll, behavior: 'smooth' });

      // 翻页滚动完成后，准确检测位于视口顶部的真实可见段落并予以高亮（杜绝高亮不可见段落）
      setTimeout(() => {
        if (targetP && targetP.isConnected) {
          const r = targetP.getBoundingClientRect();
          if (r.bottom > 75 && r.top < window.innerHeight && r.top >= 40 && r.top <= 220) {
            highlightParagraph(targetP, 2500);
            return;
          }
        }
        const topInfo = getVisibleParagraph();
        if (topInfo?.el) {
          highlightParagraph(topInfo.el, 2500);
        }
      }, 280);
    } else if (event.key === 'ArrowRight') {
      // 往下翻一页：把视口底部的那一行移到顶部并高亮，标出与上一页的衔接处
      event.preventDefault();
      const content = document.querySelector('article .markdown');
      const bottomLine = content && findLine(content, window.innerHeight - 2, window.innerHeight * 0.6);
      if (bottomLine) {
        highlightLine(content, bottomLine);
        window.scrollBy({ top: bottomLine.top - LINE_PAGE_GAP, behavior: 'smooth' });
        return;
      }

      // 回退：找不到正文行时按段落翻页
      const targetP = getBottomParagraph();
      const scrollDist = targetP ? targetP.getBoundingClientRect().top - 75 : (window.innerHeight - 100);
      const actualScroll = scrollDist > 40 ? scrollDist : (window.innerHeight - 100);

      window.scrollBy({ top: actualScroll, behavior: 'smooth' });

      // 翻页滚动完成后，准确检测位于视口顶部的真实可见段落并予以高亮（杜绝高亮不可见段落）
      setTimeout(() => {
        if (targetP && targetP.isConnected) {
          const r = targetP.getBoundingClientRect();
          if (r.bottom > 75 && r.top < window.innerHeight && r.top >= 40 && r.top <= 220) {
            highlightParagraph(targetP, 2500);
            return;
          }
        }
        const topInfo = getVisibleParagraph();
        if (topInfo?.el) {
          highlightParagraph(topInfo.el, 2500);
        }
      }, 280);
    }
  }, [getVisibleParagraph, getBottomParagraph, getPrevPageParagraph]);

  useEffect(() => {
    window.addEventListener('keydown', handleKeyDown);

    return () => {
      window.removeEventListener('keydown', handleKeyDown);
    };
  }, [handleKeyDown]);

  useEffect(() => {
    const hash = decodeHash(location.hash);
    let cleanup;
    if (hash) {
      cleanup = locateParagraph(hash, 0, { behavior: 'auto', realign: true });
    }
    // AI 搜索结果带 ?hl=起-止，首段由 locateParagraph 高亮，其余段落一并高亮
    const range = new URLSearchParams(location.search).get('hl')?.match(/^(\d+)-(\d+)$/);
    if (range) {
      highlightParagraphRange(Number(range[1]), Number(range[2]));
    }
    return cleanup;
  }, [location.hash, location.pathname, location.search]);

  // 地址栏带 ?wide / ?wide=1 / ?wide=true 时自动启用宽屏阅读（同一路由只触发一次，手动退出后不强制切回）
  useEffect(() => {
    const key = `${location.pathname}${location.search}`;
    if (!isWideParam(location.search)) {
      appliedWideKeyRef.current = '';
      return undefined;
    }
    if (appliedWideKeyRef.current === key) return undefined;

    if (enterWidescreen({ preserveScroll: true })) {
      appliedWideKeyRef.current = key;
      return undefined;
    }
    // 路由切换首帧正文可能尚未挂载，延后一帧重试
    const raf = requestAnimationFrame(() => {
      if (enterWidescreen({ preserveScroll: true })) {
        appliedWideKeyRef.current = key;
      }
    });
    return () => cancelAnimationFrame(raf);
  }, [location.pathname, location.search, enterWidescreen]);

  useEffect(() => {
    const handleHashChange = () => {
      const hash = decodeHash(window.location.hash);
      if (hash) {
        locateParagraph(hash, 0, { behavior: 'smooth', realign: false });
      }
    };
    window.addEventListener('hashchange', handleHashChange);
    return () => window.removeEventListener('hashchange', handleHashChange);
  }, []);

  return (
    <>
      <ReaderToolbar
        onToggleWidescreen={handleWidescreen}
        isWidescreen={isWidescreen}
      />
      <LineJump />
      <DocRoot {...props} />
    </>
  );
}
