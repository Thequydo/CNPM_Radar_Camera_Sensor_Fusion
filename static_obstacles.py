"""Vùng tiền cảnh từ độ sâu tương đối. Không suy ra mét hoặc vận tốc."""
import cv2
import numpy as np

from detector_worker import Detection


def _candidates(depth):
    if depth is None or depth.ndim != 2 or not depth.size or not np.isfinite(depth).all():
        return []
    z = cv2.GaussianBlur(depth.astype(np.float32), (5, 5), 0)
    h, w = z.shape
    lo, hi = np.percentile(z, [5, 99])
    if hi - lo < max(.04, .12 * hi):
        return []
    mask = (z > lo + .65 * (hi - lo)).astype(np.uint8)
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    _, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
    boxes = []
    for k, (x, y, bw, bh, area) in enumerate(stats[1:], 1):
        if area < .012 * h * w or area > .92 * h * w or area < .35 * bw * bh:
            continue
        if min(bw / w, bh / h) < .055 or (bw > .88 * w and bh < .60 * h):
            continue
        # Loại vùng chuyển tiếp thoải như sàn, tường hoặc vệt sáng dọc biên.
        region = (labels == k).astype(np.uint8)
        border = (cv2.dilate(region, np.ones((11, 11), np.uint8)) - region).astype(bool)
        if not border.any() or np.median(z[region > 0]) - np.median(z[border]) < .22 * (hi - lo):
            continue
        boxes.append((x / w, y / h, (x + bw) / w, (y + bh) / h))
    return boxes


def _overlap(a, b):
    inter = max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(0, min(a[3], b[3]) - max(a[1], b[1]))
    area_a = (a[2] - a[0]) * (a[3] - a[1])
    area_b = (b[2] - b[0]) * (b[3] - b[1])
    return inter / max(area_a, area_b, 1e-6), inter / max(area_a, 1e-6)


class StaticForeground:
    """Xác nhận qua hai bản đồ mới, kể cả khi vật hoàn toàn không di chuyển."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.stamp = 0.
        self.previous = []
        self.stable = []

    def detect(self, depth, stamp, now, shape, known):
        if depth is None or not stamp or not 0 <= now - stamp <= .45 or stamp < self.stamp:
            self.reset()
            return []
        if stamp != self.stamp:
            boxes = _candidates(depth)
            self.stable = [b for b in boxes if stamp - self.stamp <= .50
                           and any(_overlap(b, p)[0] >= .55 for p in self.previous)]
            self.previous, self.stamp = boxes, stamp
        h, w = shape[:2]
        found = []
        for b in self.stable:
            if any(_overlap(b, (d.x1/w, d.y1/h, d.x2/w, d.y2/h))[1] > .45 for d in known):
                continue
            found.append(Detection(b[0]*w, b[1]*h, b[2]*w, b[3]*h, 0., -2, "Vật cản"))
        return found
