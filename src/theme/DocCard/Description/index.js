import React from 'react';
import Description from '@theme-original/DocCard/Description';

// 文档开头紧跟 <SectionAudio / <SectionVideo / <details><summary>目录</summary> 时，Docusaurus 提取的摘要无阅读价值，直接隐藏
const JUNK_DESC = /^\s*(?:<Section(?:Audio|Video)\b|目录\s*$)/;

export default function DocCardDescriptionWrapper(props) {
  if (!props.description || JUNK_DESC.test(props.description)) {
    return null;
  }
  return <Description {...props} />;
}
