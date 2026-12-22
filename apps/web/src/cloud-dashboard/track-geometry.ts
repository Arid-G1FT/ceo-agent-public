type Point = [number, number];

// Source coordinates follow source_display_path() in ui-proposals/render_circuit_and_home.py.
// Separate the adjoining lanes at the southwest turn and the inner fork while retaining the source silhouette.
const trace: Point[] = [
  [630, 244], [657, 244], [684, 248], [702, 259], [710, 280], [710, 300],
  [701, 319], [683, 333], [655, 342], [637, 344], [620, 350], [575, 352],
  [525, 356], [470, 360], [410, 363], [345, 366], [280, 370], [215, 373],
  [155, 376], [111, 379], [99, 385], [88, 396], [80, 411], [71, 418],
  [62, 416], [59, 408], [64, 394], [77, 379], [93, 365], [106, 343],
  [118, 318], [136, 286], [151, 249], [165, 216], [176, 188], [179, 181],
  [174, 175], [158, 171], [143, 176], [128, 179], [116, 179], [108, 174],
  [106, 164], [110, 153], [118, 147], [130, 150], [146, 156], [165, 160],
  [187, 161], [214, 157], [246, 149], [280, 143], [314, 138], [340, 134],
  [367, 121], [394, 105], [418, 88], [439, 76], [447, 74], [452, 81],
  [454, 98], [451, 125], [447, 152], [442, 180], [435, 205], [427, 231],
  [417, 260], [415, 273], [421, 286], [431, 294], [443, 298], [456, 294],
  [464, 283], [466, 267], [466, 234], [465, 196], [462, 158], [459, 131],
  [460, 118], [467, 111], [483, 108], [505, 108], [540, 107], [580, 107],
  [620, 108], [660, 110], [692, 111], [713, 119], [724, 133], [729, 149],
  [725, 163], [713, 173], [692, 177], [663, 178], [630, 177], [594, 177],
  [565, 178], [546, 183], [536, 193], [533, 205], [537, 218], [549, 230],
  [568, 241], [592, 244], [620, 244], [630, 244],
];

function interpolate([x, y]: Point, [nextX, nextY]: Point, fraction: number): Point {
  return [x + (nextX - x) * fraction, y + (nextY - y) * fraction];
}

function smooth(points: Point[]): Point[] {
  const result = points.slice(1).flatMap((end, index) => [
    interpolate(points[index], end, 0.25), interpolate(points[index], end, 0.75),
  ]);
  return [...result, result[0]];
}

export const circuitPoints = smooth(smooth(trace));
export const mapBounds = { x: 32, y: 46, width: 722, height: 405 };

const distances = [0];
circuitPoints.slice(1).forEach(([x, y], index) => {
  const [previousX, previousY] = circuitPoints[index];
  distances.push(distances[index] + Math.hypot(x - previousX, y - previousY));
});
const lap = distances.at(-1)!;

export function pointOnCircuit(fraction: number): Point {
  const target = lap * fraction;
  const index = distances.findIndex((distance) => distance > target);
  if (index < 1) return circuitPoints[0];
  const start = distances[index - 1];
  return interpolate(circuitPoints[index - 1], circuitPoints[index], (target - start) / (distances[index] - start));
}

function linePath(points: Point[]): string {
  return 'M' + points.map(([x, y]) => [x.toFixed(2), y.toFixed(2)].join(' ')).join(' L');
}

export const circuitPath = linePath(circuitPoints) + ' Z';

export function sectorPath(start: number, end: number): string {
  const points = circuitPoints.filter((_, index) => distances[index] > lap * start && distances[index] < lap * end);
  return linePath([pointOnCircuit(start), ...points, pointOnCircuit(end)]);
}
