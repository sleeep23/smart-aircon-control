"""Shared frame overlay for the live console and the offline demo renderer."""
import math


def annotate(image, decision, origin=(.5, .5), offset_deg=0.):
    """Draw sectors, tracks, ROI, heat sources and avoid zones on a BGR frame (in place)."""
    import cv2
    import numpy as np
    height, width = image.shape[:2]
    center = (round(width*origin[0]), round(height*origin[1]))
    radius = math.hypot(width, height)
    for i in range(6):
        boundary = math.radians(offset_deg+i*60-30)
        end = (round(center[0]+radius*math.cos(boundary)), round(center[1]-radius*math.sin(boundary)))
        cv2.line(image, center, end, (160, 160, 160), 1)
        angle = math.radians(offset_deg+i*60)
        label = (round(center[0]+width*.23*math.cos(angle)), round(center[1]-height*.3*math.sin(angle)))
        plan = decision.get('sector_plan') or {}
        selected = f'S{i+1}' in plan if plan else decision.get('selected_sector') == f'S{i+1}'
        cv2.putText(image, f'S{i+1}', label, cv2.FONT_HERSHEY_SIMPLEX, .7,
                    (80, 240, 80) if selected else (230, 230, 230), 2)
    box = decision.get('bbox_xywh')
    if box:
        x, y, w, h = map(round, box)
        cv2.rectangle(image, (x, y), (x+w, y+h), (80, 240, 80), 2)
        confidence = decision.get('detection_confidence')
        if confidence is not None:
            cv2.putText(image, f"{decision.get('class_name') or 'target'} {confidence:.2f}", (x, max(15, y-6)),
                        cv2.FONT_HERSHEY_SIMPLEX, .5, (80, 240, 80), 1)
    for target in decision.get('targets') or []:
        x, y, w, h = map(round, target['bbox_xywh'])
        colour = (80, 240, 80) if target['state'] == 'confirmed' else (0, 200, 255)
        cv2.rectangle(image, (x, y), (x+w, y+h), colour, 2)
        cv2.putText(image, f"#{target['track_id']} {target.get('aim') or ''} {target.get('aim_sector') or ''}",
                    (x, max(15, y-6)), cv2.FONT_HERSHEY_SIMPLEX, .5, colour, 1)
    objective = decision.get('objective') or {}
    diagonal = math.hypot(width, height)
    # Excluded sectors (avoid zones) tinted red, heat influence as translucent discs.
    layer = image.copy()
    for name in objective.get('excluded_sectors', []):
        i = int(name[1:])-1
        a1, a2 = math.radians(offset_deg+i*60-30), math.radians(offset_deg+i*60+30)
        points = [center]+[(round(center[0]+radius*math.cos(a1+(a2-a1)*k/12)),
                            round(center[1]-radius*math.sin(a1+(a2-a1)*k/12))) for k in range(13)]
        cv2.fillPoly(layer, [np.array(points, np.int32)], (40, 40, 200))
    for source in objective.get('heat_sources', []):
        point = (round(source['x']*width), round(source['y']*height))
        reach_px = round(source.get('radius', .05)*diagonal) if objective.get('geometry_unit', 'diag') == 'diag' else 40
        colour = (30, 120, 250) if source['kind'] == 'active' else (60, 180, 230)
        cv2.circle(layer, point, reach_px, colour, -1)
    cv2.addWeighted(layer, .25, image, .75, 0, image)
    for source in objective.get('heat_sources', []):
        point = (round(source['x']*width), round(source['y']*height))
        cv2.circle(image, point, 10, (30, 120, 250), -1)
        cv2.putText(image, f"{source['id']} +{source['delta_t']:.0f}K", (point[0]+14, point[1]+5),
                    cv2.FONT_HERSHEY_SIMPLEX, .7, (20, 90, 230), 2, cv2.LINE_AA)
    for zone in objective.get('avoid_zones', []):
        point = (round(zone['x']*width), round(zone['y']*height))
        cv2.drawMarker(image, point, (40, 40, 220), cv2.MARKER_TILTED_CROSS, 30, 3)
        cv2.putText(image, f"avoid {zone['id']}", (point[0]+16, point[1]+5),
                    cv2.FONT_HERSHEY_SIMPLEX, .7, (40, 40, 220), 2, cv2.LINE_AA)
    roi = decision.get('roi_xyxy')
    if roi:
        cv2.rectangle(image, tuple(roi[:2]), tuple(roi[2:]), (255, 160, 0), 1)
    cv2.circle(image, center, 5, (255, 255, 255), -1)
    sectors = ','.join(sorted(decision.get('sector_plan') or {})) or decision.get('selected_sector') or '-'
    cv2.putText(image, f"DRY RUN | {decision.get('status')} | {sectors}",
                (12, 28), cv2.FONT_HERSHEY_SIMPLEX, .6, (80, 240, 80), 2)
    return image
