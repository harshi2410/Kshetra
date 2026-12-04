import { describe, it, expect } from 'vitest';
import {
  cadPolygonToGeoPolygonAroundCenter,
  createCadToSatelliteProjector,
  isPointInPolygon,
} from './geoProjection';

describe('CAD to Satellite Boundary Projection', () => {
  const lShapeCad = [
    [134, 115],
    [785, 114],
    [786, 365],
    [567, 368],
    [565, 596],
    [135, 596],
    [134, 115],
  ];

  it('preserves exact 6-vertex L-shape and upright orientation on satellite coordinates', () => {
    const satCoords = cadPolygonToGeoPolygonAroundCenter(lShapeCad, 18.5204, 73.8567, true);
    expect(satCoords).toHaveLength(6);

    // Top-left (y=115) must be further North (larger lat) than bottom-left (y=596)
    expect(satCoords[0][0]).toBeGreaterThan(satCoords[5][0]);
    // Top-right (x=785) must be further East (larger lng) than top-left (x=134)
    expect(satCoords[1][1]).toBeGreaterThan(satCoords[0][1]);
    // Inner step vertex (idx 3, x=567) must be West of right edge (idx 2, x=786)
    expect(satCoords[3][1]).toBeLessThan(satCoords[2][1]);
  });

  it('projects interior CAD plots strictly inside the projected satellite L-shape', () => {
    const satCoords = cadPolygonToGeoPolygonAroundCenter(lShapeCad, 18.5204, 73.8567, true);
    const projectPoint = createCadToSatelliteProjector(lShapeCad, satCoords, null);

    // Point in the top-right wing of the L-shape (x=700, y=220)
    const topRightWing = projectPoint(700, 220);
    expect(isPointInPolygon(topRightWing, satCoords)).toBe(true);

    // Point in the bottom-left leg of the L-shape (x=300, y=500)
    const bottomLeg = projectPoint(300, 500);
    expect(isPointInPolygon(bottomLeg, satCoords)).toBe(true);

    // Point in the empty cutout notch (x=700, y=500) must be OUTSIDE the L-shape
    const emptyNotch = projectPoint(700, 500);
    expect(isPointInPolygon(emptyNotch, satCoords)).toBe(false);
  });
});
