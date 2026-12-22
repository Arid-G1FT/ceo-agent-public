// Original 1-unit pixel artwork. The same seated portraits are used in the directory and inspector.
const styles = [
  ['#28304d', '#424e71', '#ffc987', '#4976be'], ['#703746', '#b55841', '#ffca9b', '#e68138'],
  ['#243450', '#3f5374', '#f0af79', '#308f8d'], ['#493355', '#81587c', '#ffd7b3', '#c66887'],
  ['#20505f', '#2f8384', '#f5bd8c', '#3978bb'], ['#86582e', '#dd8d38', '#ffd6ac', '#45855a'],
  ['#562f32', '#914d3c', '#cf865d', '#486399'], ['#3c3048', '#5b4464', '#ffbf8b', '#664ba8'],
  ['#713646', '#be5144', '#efa779', '#af4838'], ['#4a3b3c', '#87644c', '#ffcda0', '#417781'],
];

export function Portrait({ index, desk = false }: { index: number; desk?: boolean }) {
  const n = index % styles.length;
  const [hair, light, skin, shirt] = styles[n];
  const long = [1, 3, 4, 8].includes(n);
  return <svg viewBox={desk ? '0 0 60 48' : '18 0 24 24'} shapeRendering="crispEdges" aria-hidden="true">
    {desk && <g>
      <path fill="#25374c" opacity=".22" d="M4 36h54v10H4zM10 45h40v2H10z" />
      <path fill="#233147" d="M17 25V11h2V9h22v2h2v14z" />
      <path fill="#526478" d="M18 24V12h24v12z" />
    </g>}
    <g transform="translate(18 0)">
      {long && <path fill={hair} d="M3 9h17v6h2v6H1v-6h2z" />}
      {[1, 4].includes(n) && <path fill={hair} d="M12 5V1h2V0h6v1h2v5h-3v3z"/>}
      {n === 8 && <path fill={hair} d="M3 6H0V2h5v2h15V2h4v5h-3v6H3z"/>}
      <path fill="#263146" d="M3 25v-5h2v-2h4v-3h6v3h4v2h2v5z" />
      <path fill={shirt} d="M4 25v-5h3v-1h10v1h3v5z" />
      <path fill="#fff6df" d="M8 19h8v2h-2v2h-1v2h-2v-2h-1v-2H8z" />
      <path fill="#ba7357" d="M9 15h6v4h-1v1h-4v-1H9z" />
      <path fill={hair} d="M3 12V6h1V4h2V3h2V2h9v1h2v1h1v2h1v8h-2v2h-2v1h-2v1H9v-1H6v-2H4v-3z" />
      <path fill={skin} d="M6 8h12v3h2v3h-2v1h-1v1h-2v1H9v-1H7v-1H6v-1H4v-3h2z" />
      <path fill="#ad503b" opacity=".25" d="M6 8h12v2H7v4H6zM7 14v1h3v1h5v1H9v-1H7z" />
      <path fill={hair} d={long ? 'M4 7h15v6h-1v-3h-2V9h-2V7h-1v2h-3v1H7v3H5z'
        : 'M4 6h16v6h-2V9h-3V8h-2v1h-2v1H8V9H6v3H4z'} />
      <path fill={light} d="M6 6V5h1V4h3V3h5v1h-4v1H9v1zM16 5h2v2h-1V6h-1z" />
      {[2, 5, 7].includes(n) && <path fill={hair} d="M4 7V3h2v1h2V1h1V0h1v2h3V1h3v2h2v4z"/>}
      {n === 1 && <path fill="#ffd665" d="M5 7h2v2H5zM7 5h1v2H7z" />}
      {n === 3 && <path fill="#f09abb" d="M3 7h2V5h2V4h10v1h2v2h-2V6h-2V5H8v1H6v2H3z"/>}
      {n === 9 && <path fill="#e5a442" d="M3 8V5h2V3h3V2h8v1h3v2h2v2h-1v1zM15 7h8v2h-8z"/>}
      <path fill="#322a37" d="M8 11h2v3H8zM14 11h2v3h-2zM11 15h2v1h-2z"/>
      <path fill="#f28b72" d="M7 14h2v1H7zM15 14h2v1h-2z"/>
      {[0, 6, 8].includes(n) && <path fill="none" stroke="#313449" d="M6.5 10.5h4v3h-4zM13.5 10.5h4v3h-4zM10 11.5h4"/>}
      {[2, 7].includes(n) && <g>
        <path fill="#151e38" d="M2 14V7h1V5h1V4h2V2h3V1h7v1h3v2h2v2h1v8h-4V9h2V6h-1V4h-2V3H8v1H6v1H5v2H4v2h2v5z" />
        <path fill="#7cc9e5" d="M2 10h2v4H2zM20 10h2v4h-2z" />
      </g>}
      {n === 0 && <path fill="#e8a335" d="M11 21h2v4h-2z"/>}
    </g>
    {desk && <g>
      <path fill="#493344" d="M3 29v-6h54v7H3zm4 0h5v15H7zm38 0h8v15h-8z" />
      <path fill="#936048" d="M8 30h2v12H8zm39 0h4v12h-4z"/>
      <path fill="#b8794d" d="M4 24h52v12H4z" />
      <path fill="#815041" d="M4 35h52v5H4z"/>
      <path fill="#d3965a" d="M5 36h50v2H5z" />
      <path fill="#ffcc82" d="M4 24h52v10H4z" />
      <path fill="#ffe4a9" d="M4 24h52v1H4zm0 9h52v1H4z" />
      <path fill="#7b4d46" d="M6 38h48v1H6zm30 1h16v4H36z"/>
      <path fill="#b87d52" d="M37 39h14v3H37z"/>
      <path fill="#553a3e" d="M42 39h5v1h-5z" />
      <path fill={skin} d="M21 23h4v3h-4zm14 0h4v3h-4z"/>
      <path fill="#c28a56" d="M8 29h23v3H8zm26 0h12v1H34z" />
      <path fill="#e4f6ed" d="M33 26h11v4H33z" />
      <path fill="#7895a3" d="M34 27h8v1h-8zm0 2h6v1h-6z" />
      <path fill="#243148" d="M9 17h20v12H9zm8 12h4v2h-4zm-3 2h10v1H14z"/>
      <path fill="#48546d" d="M10 18h18v9H10z"/>
      <path fill="#65768b" d="M10 18h18v1H10zM17 28h4v2h-4z"/>
      <path fill="#b8d7d9" d="M18 22h2v2h-2z"/>
      <path fill="#78ebe8" d="M26 27h2v1h-2z"/>
      <path fill="#72483e" d="M46 25h5v1h2v3h-2v1h-5z"/>
      <path fill={shirt} d="M46 25h5v4h-5z"/>
      <path fill="#fff7db" d="M46 25h5v1h-5zm5 2h1v1h-1z"/>
    </g>}
  </svg>;
}

function Plant({ x, y }: { x: number; y: number }) {
  return <g transform={`translate(${x} ${y})`}>
    <path fill="#472842" opacity=".22" d="M-6 0H8v2H-6z"/>
    <path fill="#945345" d="M-6-10H6v3H5v5H4v3h-8v-3h-1v-5h-1z"/>
    <path fill="#f08855" d="M-5-9H5v2H3v5H2v2h-5v-2h-1v-5h-1z"/>
    <path fill="#ffbf78" d="M-6-10H6v2H-6zm2 4h1v4h-1z"/>
    <path fill="#235548" d="M-2-9v-5h-5v-2h-2v-5h5v2h2v-8h4v-3h2v9h4v-2h3v6H9v3H5v2H2v3z"/>
    <path fill="#379168" d="M-7-14v-3h-3v-4h5v2h3v3h2v-4h-3v-3h-1v-5h4v2h2v6h1v-4h5v2H6v4h-3v3h2v-2h6v2H9v3H5v1H3v-3H1v4h-2v-4z"/>
    <path fill="#8cc95c" d="M-4-28h3v3H1v3h-3v-3h-2zm6 8v-5h2v-2h4v3H6v2H4v2zm-9 6h-3v-3h5v1h2v2h-2v2h-2zm14-3h4v2H7v2H5v-2h2z"/>
  </g>;
}

function Books({ x, y }: { x: number; y: number }) {
  return <g transform={`translate(${x} ${y})`}>
    <path fill="#644047" d="M0 0h28v30H0z"/>
    <path fill="#8f5944" d="M2 3h24v24H2z"/>
    <path fill="#d48851" d="M0 0h28v2H0zm1 2h2v26H1zm24 0h2v26h-2zM2 14h24v2H2zm0 12h24v2H2z"/>
    <path fill="#ffcc7b" d="M0 0h28v1H0zm2 14h24v1H2zm0 12h24v1H2z"/>
    <path fill="#65c5c2" d="M4 6h3v8H4zm11 15h8v2h-8z"/>
    <path fill="#e97458" d="M8 4h3v10H8zm-1 14h4v8H7z"/>
    <path fill="#ffcf65" d="M11 5h2v9h-2zm1 14h2v7h-2zm5-13h6v7h-6z"/>
    <path fill="#fff4d2" d="M4 8h3v1H4zm4-2h3v1H8zm8 17h7v2h-7zm-12-4h2v7H4zm14-11h4v4h-4z"/>
    <path fill="#466e85" d="M5 21h1v1H5zm3-1h2v1H8zm9-1h6v2h-6z"/>
  </g>;
}

export function Room({ color }: { color: number }) {
  const [mat, shadow, trim, light] = [
    ['#65b9ad', '#337f81', '#265966', '#b1e3c2'],
    ['#e89a63', '#b96753', '#8c4843', '#ffcf86'],
    ['#939cda', '#6665a6', '#4e4a7e', '#d3c8ff'],
  ][color % 3];
  return <svg className="pixel-back" viewBox="0 0 160 208" preserveAspectRatio="none" shapeRendering="crispEdges" aria-hidden="true">
    <defs>
      <pattern id={'planks-' + color} patternUnits="userSpaceOnUse" width="48" height="24">
        <rect width="48" height="24" fill="#edb776"/>
        <path fill="#f1c38c" d="M0 0h19v7H0zm23 9h25v7H23zm-12 7h24v8H11z"/>
        <path fill="#d08757" opacity=".56" d="M0 7h48v1H0zm0 8h48v1H0zm0 8h48v1H0zM18 0h1v7h-1zM1 8h1v7H1zm34 8h1v7h-1z"/>
        <path fill="#ffdb9a" d="M20 1h19v1H20zM4 9h41v1H4zm9 9h15v1H13zM1 2h7v1H1z"/>
      </pattern>
    </defs>
    <rect width="160" height="208" fill={'url(#planks-' + color + ')'}/>
    <path fill="#352943" opacity=".25" d="M0 20h160v18H6v149H0z"/>
    <path fill={trim} d="M0 0h160v32H0z"/>
    <path fill={shadow} d="M0 4h160v23H0z"/>
    <path fill={mat} d="M0 4h160v2H0zm0 20h160v3H0z"/>
    <path fill={light} d="M0 1h160v2H0z"/>
    <path fill={shadow} d="M11 42h138v133H11z"/>
    <path fill={mat} d="M12 42h136v130H12z"/>
    <path fill="none" stroke={light} opacity=".65" d="M15 45h130v124H15zM17 47h126v120H17z"/>
    <path fill={trim} opacity=".19" d="M13 114h134v2H13zM13 109h134v1H13z"/>
    <path fill={light} opacity=".36" d="M14 113h131v1H14zM15 117h130v1H15z"/>
    <path fill="#fffce1" opacity=".13" d="M18 33h47L10 148H0v-45zm56 0h10L0 203v-19z"/>
    {color % 2 === 0 ? <><Plant x={21} y={46}/><Books x={123} y={12}/></> : <><Books x={8} y={12}/><Plant x={140} y={46}/></>}
    <path fill="#625061" d="M0 0h4v173H0zm156 0h4v173h-4z"/>
    <path fill="#e4d0ae" d="M0 2h2v167H0zm157 0h3v169h-3z"/>
    <path fill="#927169" d="M2 2h1v168H2zm154 0h1v168h-1z"/>
    <path fill="#735346" d="M0 183h39v18H0zm120 0h40v18h-40z"/>
    <path fill={mat} d="M0 184h37v13H0zm123 0h37v13h-37z"/>
    <path fill={light} d="M0 184h38v2H0zm122 0h38v2h-38z"/>
    <path fill={shadow} d="M0 195h37v3H0zm122 0h38v3h-38z"/>
    <path fill="#754a49" opacity=".28" d="M58 184h44v16H58z"/>
    <path fill="#fff2c1" d="M75 193h3v-2h2v-2h1v2h2v2h3v2h-4v-2h-3v2h-4z"/>
    <Plant x={color === 1 ? 15 : 144} y={194}/>
  </svg>;
}

export function Studio() {
  return <svg className="pixel-back" viewBox="0 0 480 108" preserveAspectRatio="none" shapeRendering="crispEdges" aria-hidden="true">
    <defs>
      <linearGradient id="daylight" x2="0" y2="1">
        <stop stopColor="#52b4e2"/><stop offset="1" stopColor="#d9f1e1"/>
      </linearGradient>
      <pattern id="city-windows" width="5" height="6" patternUnits="userSpaceOnUse">
        <path d="M1 1h2v3H1z" fill="#ddf5fc" opacity=".6"/>
      </pattern>
      <pattern id="tile" width="32" height="24" patternUnits="userSpaceOnUse">
        <path fill="#e2caab" d="M0 0h32v24H0z"/>
        <path fill="#ecd8bb" d="M0 0h16v12H0zm16 12h16v12H16z"/>
        <path stroke="#896a68" opacity=".2" d="M0 0h32M0 12h32M0 0v24M16 0v24"/>
      </pattern>
    </defs>
    <path fill="url(#daylight)" d="M0 0h480v63H0z"/>
    {[20, 117, 220, 290, 377, 458].map((x, i) => <path key={x} transform={`translate(${x} ${13 + 4 * (i % 3)})`}
      fill="#effbf5" d="M-23 0v-3h8v-4h6v-3H3v3h6v4h7v2h9v2h-48z"/>)}
    {Array.from({ length: 30 }, (_, i) => {
      const h = 12 + (i * 17) % 29;
      return <g key={i} transform={`translate(${i * 16} ${61 - h})`}>
        <path fill="#8fcada" d="M-6 8h10v34H-6zM3-5h8v5H3zM9-9h1v5H9z"/>
        <rect width={12} height={h} fill={['#7ab2ca', '#65a1be', '#8abbd1'][i % 3]}/>
        <rect width={10} height={h} fill="url(#city-windows)"/>
      </g>;
    })}
    <path fill="url(#tile)" d="M0 56h480v52H0z"/>
    <path fill="#527697" d="M0 12h480v2H0zm0 41h480v6H0z"/>
    <path fill="#c8e9e4" d="M0 11h480v1H0zm0 41h480v2H0z"/>
    {Array.from({ length: 11 }, (_, i) => <g key={i} transform={`translate(${i * 48} 0)`}>
      <path fill="#355270" d="M-2 0h5v57h-5z"/><path fill="#d6ecde" d="M-2 0h2v54h-2z"/>
      <path opacity=".16" fill="#fff" d="M33 0h12L15 53H3zm-9 0h5L3 46v-9z"/>
    </g>)}
    <path fill="#456076" d="M0 0h480v4H0zm0 55h480v7H0z"/>
    <path fill="#ffe7bb" d="M0 54h480v2H0z"/>
    <path fill="#fff6ba" opacity=".3" d="M55 62h83l-40 46H15zm99 0h17l-40 46h-17zm130 0h92l-40 46h-92z"/>
    <path fill="#454960" opacity=".2" d="M0 61h480v4H0zM5 68h168v22H5zm327 0h133v12H332z"/>
    <path fill="#ab6c51" d="M64 69h101v33H64z"/><path fill="#e8ab6f" d="M65 70h99v30H65z"/>
    <path stroke="#ffda93" fill="none" d="M68 73h93v24H68z"/>
    <path fill="#773f41" d="M76 49h76v23h-3v3h-4v-2H84v2h-5v-3h-3z"/>
    <path fill="#bc5a42" d="M78 49h72v21H78z"/>
    {[83, 104, 125].map(x => <g key={x} transform={`translate(${x} 0)`}>
      <path fill="#eb8352" d="M0 48h20v12H0zM0 62h20v5H0z"/>
      <path fill="#ffb969" d="M0 48h20v2H0zm0 13h20v2H0z"/>
    </g>)}
    <path fill="#ffd27d" d="M86 54h10v10H86zm46 0h8v10h-8z"/>
    <path fill="#7e4b3c" d="M98 77h34v12H98zm2 10h3v5h-3zm27 0h3v5h-3z"/>
    <path fill="#fac683" d="M98 77h34v9H98z"/>
    <path fill="#f5f5dd" d="M104 78h7v6h-7zm16-1h4v4h-4z"/>
    <path fill="#468a87" d="M105 79h5v3h-5zm15 0h4v3h-4z"/>
    <Books x={6} y={38}/><Plant x={53} y={69}/><Plant x={170} y={72}/>
    <path fill="#59677b" d="M312 61h37v21h-37zM316 82h4v3h-4zm25 0h4v3h-4z"/>
    <path fill="#fff2d2" d="M312 59h37v18h-37z"/><path fill="#afc9bc" d="M314 63h15v12h-15zm17 0h16v12h-16z"/>
    <path fill="#424558" d="M318 43h18v16h-18z"/>
    <path fill="#acbfc2" d="M319 44h16v3h-16zm2 6h11v2h-11zm4 4h4v4h-4z"/>
    <path fill="#6e4945" d="M354 42h64v39h-64z"/>
    <path fill="#dbc091" d="M356 44h60v35h-60z"/>
    <path fill="#fff8de" d="M359 47h15v22h-15zm20 7h17v17h-17zm21-6h12v15h-12z"/>
    <path fill="#ec7360" d="M366 46h2v3h-2zm16 6h2v3h-2zm15 15h10v8h-10z"/>
    <path fill="#528495" d="M361 53h11v2h-11zm0 4h8v1h-8zm20 1h12v1h-12zm22-7h6v7h-6z"/>
    <path fill="#f8e350" d="M373 62h9v9h-9zm16-16h8v8h-8z"/>
    <path fill="#435370" d="M442 36h30v49h-30z"/>
    <path fill="#4882a5" d="M443 37h27v46h-27z"/>
    <path fill="#182c46" d="M445 39h20v30h-20zm4 36h16v5h-16z"/>
    {[40, 50, 60].map(y => <g key={y} transform={`translate(446 ${y})`}>
      <path fill="#fa7859" d="M0 1h3v5H0zm12 0h3v5h-3z"/><path fill="#ffdf84" d="M4 0h3v6H4zm12 0h2v6h-2z"/>
      <path fill="#67dad4" d="M8 0h3v6H8zM0 7h18v1H0z"/>
    </g>)}
    <path fill="#b2eff4" d="M466 61h3v6h-3zm-22-24h26v2h-26z"/>
    <Plant x={428} y={85}/><Plant x={292} y={83}/>
    <path fill="#3d384c" d="M194 0h4v14h-4zm88 0h4v14h-4zM177 12h126v12H177z"/>
    <path fill="#ffe2a1" d="M179 14h122v2H179z"/>
    <path fill="#f9b961" d="M179 16h122v1H179z"/>
  </svg>;
}
