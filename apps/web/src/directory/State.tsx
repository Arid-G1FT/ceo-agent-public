import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { directoryPath } from './model';
export function useOnline() {
  const [value,set]=useState(navigator.onLine);
  useEffect(()=>{ const change=()=>set(navigator.onLine); window.addEventListener('online',change); window.addEventListener('offline',change);
    return ()=>{window.removeEventListener('online',change); window.removeEventListener('offline',change);}; },[]);
  return value;
}
export function Unavailable() {
  return <p role="status">无法确认这是本项目本轮可处理的原项。记录可能已处理、被撤回或暂时无法读取。 <Link to={directoryPath}>返回跨项目目录</Link></p>;
}
