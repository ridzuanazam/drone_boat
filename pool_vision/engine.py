"""Pool-only vision and decision review. Never constructs an actuator command."""
from collections import deque
from io import BytesIO
import base64
import time
import numpy as np
import torch
from torch import nn
from torch.nn import functional as F
from torchvision.models import mobilenet_v3_small
from torchvision.transforms.functional import pil_to_tensor
from PIL import Image, ImageDraw

SIZE = (256, 256)
class WaterNet(nn.Module):
    """Input: Bx3x256x256 RGB floats in [0,1]. Output: one water logit per pixel."""
    def __init__(self):
        super().__init__()
        weights = None
        self.encoder = mobilenet_v3_small(weights=weights).features[:12].requires_grad_(False)
        self.register_buffer("mean", torch.tensor([0.485, 0.456, 0.406]).view(1,3,1,1))
        self.register_buffer("std", torch.tensor([0.229, 0.224, 0.225]).view(1,3,1,1))
        self.decoder = nn.ModuleList([
            nn.Sequential(nn.Conv2d(cin, cout, 3, padding=1, bias=False),
                          nn.BatchNorm2d(cout), nn.ReLU(inplace=True))
            for cin, cout in [(96+48, 48), (48+24, 32), (32+16, 24), (24+16, 16)]
        ])
        self.head = nn.Conv2d(16, 1, 1)

    def encode(self, x):
        x = (x - self.mean) / self.std
        features = []
        for i, layer in enumerate(self.encoder):
            x = layer(x)
            if i in (0, 1, 3, 8, 11):
                features.append(x)
        return features

    def decode(self, features):
        x = features[-1]
        for block, skip in zip(self.decoder, reversed(features[:-1]), strict=True):
            x = F.interpolate(x, skip.shape[-2:], mode="bilinear", align_corners=False)
            x = block(torch.cat((x, skip), dim=1))
        return F.interpolate(self.head(x), SIZE, mode="bilinear", align_corners=False)

    def forward(self, x):
        return self.decode(self.encode(x))


TOP, SPLIT, BOTTOM = 190, 270, 400  # y positions in the original 640 x 480 frame

# Fixed camera only. Pad the pontoon outlines and leave out the conveyor below y=399.
boat = Image.new("L", (640, 480))
for outline in [
    [(0,399),(145,265),(176,251),(199,252),(217,263),(228,289),(221,318),(160,400),(0,400)],
    [(640,377),(509,265),(489,251),(462,252),(444,262),(433,286),(438,312),(510,400),(640,400)],
    [(600,360),(640,360),(640,400),(600,400)],
]:
    ImageDraw.Draw(boat).polygon(outline, fill=1)
y, x = np.indices((480, 640))
ROI = (y >= TOP) & (y < BOTTOM) & (np.asarray(boat) == 0)
ZONES = [ROI & (x * 3 // 640 == i) for i in range(3)]
CENTRE = ROI & (x >= 230) & (x < 430)
FAR = [ZONES[0] & (y < SPLIT), CENTRE & (y < SPLIT), ZONES[2] & (y < SPLIT)]
NEAR = CENTRE & (y >= SPLIT)


SIDE_MIN, FAR_MIN, CONFIRM, LOST_LIMIT = 60, 34, 3, 6


def position(row):
    box = row["target_xyxy_conf"]
    if box is None:
        return "NONE"
    if row["track_frames"] < CONFIRM:
        return "CHECK"
    x = (box[0] + box[2]) / 1280
    return "LEFT" if x < .38 else "RIGHT" if x > .62 else "CENTRE"


def route(water, history):
    scores = [100 * water[zone].mean() for zone in ZONES]
    far = 100 * water[FAR[1]].mean()
    near = 100 * water[NEAR].mean()
    left, centre, right = scores
    if near < 90:
        action, reason = "STOP", "Near view obstructed or uncertain"
    elif centre >= 75 and far >= 40:
        action, reason = "FORWARD", "Water visible ahead"
    elif far < 40 and left >= 60 and left-right >= 15 and 100*water[FAR[0]].mean() >= max(34, far+10):
        action, reason = "TURN LEFT", "Boundary priority: left"
    elif far < 40 and right >= 60 and right-left >= 15 and 100*water[FAR[2]].mean() >= max(34, far+10):
        action, reason = "TURN RIGHT", "Boundary priority: right"
    else:
        action, reason = "STOP", "Possible wall or unclear route"
    history.append(action)
    if action != "STOP" and history.count(action) < 3:
        action, reason = "STOP", "Waiting for three matching frames"
    return scores, far, near, action, reason


def boxes_for_frame(detector, frame, device):
    # PIL supplies RGB. Keep the original 640 x 480 coordinates for both models.
    result = detector.predict(source=frame, conf=0.45, imgsz=640, device=device,
                              classes=[0], verbose=False, save=False)[0]
    if result.boxes is None or tuple(result.orig_shape) != (480, 640):
        raise ValueError("Unexpected Model A output.")
    boxes = []
    for x1, y1, x2, y2, conf, cls in result.boxes.data.cpu().tolist():
        if not (cls == 0 and 0 <= x1 < x2 <= 640 and 0 <= y1 < y2 <= 480 and 0.45 <= conf <= 1):
            raise ValueError("Invalid detector box or confidence.")
        boxes.append((x1, y1, x2, y2, conf))
    return boxes


def choose_target(boxes, previous):
    # Require the lower centre of each candidate to be in the visible pool region.
    candidates = [b for b in boxes if ROI[max(0, int(b[3])-1), int((b[0]+b[2])/2)]]
    if not candidates:
        return None, False
    if previous is not None:
        a, b, c, d, _ = previous
        old_area = (c-a)*(d-b)
        matches = []
        for box in candidates:
            l, t, r, bottom, _ = box
            area = (r-l)*(bottom-t)
            overlap = max(0, min(c,r)-max(a,l)) * max(0, min(d,bottom)-max(b,t))
            iou = overlap / (old_area + area - overlap)
            shift = np.hypot((l+r-a-c)/1280, (bottom-d)/480)
            if iou >= 0.15 and shift <= 0.12 and min(area,old_area) >= 0.40*max(area,old_area):
                matches.append((iou, box))
        if matches:
            return max(matches)[1], True
    return min(candidates, key=lambda v: (abs((v[0]+v[2])/2-320), -v[4])), False


def combine(action, reason, target, streak):
    # A box is never added back to the water mask. It cannot clear a STOP or turn.
    if target is None:
        return action, reason, "No target in view region"
    if streak < 3:
        return action, reason, f"Checking target  {streak}/3"
    centre = (target[0]+target[2])/1280
    side = "LEFT" if centre < 0.38 else "RIGHT" if centre > 0.62 else "CENTRE"
    label = f"Target {side}   /   {target[4]:.0%}"
    if action != "FORWARD":
        return action, reason, label
    if side != "CENTRE":
        return "STOP", f"Target {side.lower()}: check alignment", label
    return "FORWARD", "Target centred; water ahead", label


@torch.inference_mode()
def segment(model, frame, device):
    rgb = pil_to_tensor(frame.resize((256,256), Image.Resampling.BILINEAR))
    logits = model(rgb[None].to(device).float()/255)[0,0]
    if not torch.isfinite(logits).all():
        raise ValueError("Non-finite segmentation output.")
    mask = Image.fromarray((logits >= 0).cpu().numpy())
    return np.asarray(mask.resize(frame.size, Image.Resampling.NEAREST))


def alignment_hold(held, centred, target, matched, streak, base, action, reason):
    # Only latch if an off-centre target actually blocks a FORWARD decision.
    # An existing hold still survives target loss until three centred matches.
    # Use Part 15's aiming band, not the wider centre third used to display water.
    x = None if target is None else (target[0] + target[2]) / 1280
    if x is not None and 0.38 <= x <= 0.62:
        centred = centred + 1 if matched else 1
        if centred >= 3:
            held = False
    else:
        centred = 0
        if streak >= 3 and base == "FORWARD":
            held = True

    # Preserve all boundary STOP / TURN decisions, and any original alignment STOP.
    if held and action == "FORWARD":
        action = "STOP"
        if target is None:
            reason = "Target lost: hold for review"
        elif centred:
            reason = f"Confirming centre: {centred}/3"
        else:
            reason = "Waiting for centred target"
    return held, centred, action, reason


class Replay:
    """Independent history per clip and view. Same thresholds as Parts 16B and 17."""
    def __init__(self):
        self.history = deque(maxlen=3)
        self.held = self.approaching = False
        self.centred = self.ready = self.lost = self.streak = 0
        self.previous = self.last_side = None

    def step(self, water, boxes, saved):
        scores, far, near, base, reason = route(water, self.history)
        if boxes is None:
            target = saved["target_xyxy_conf"]
            self.streak = saved["track_frames"]
            matched = self.streak > 1
            count = saved["boxes"]
        else:
            target, matched = choose_target(boxes, self.previous)
            self.streak = self.streak + 1 if matched else int(target is not None)
            self.previous = target
            count = len(boxes)
        old, why, _ = combine(base, reason, target, self.streak)
        self.held, self.centred, prior, _ = alignment_hold(
            self.held, self.centred, target, matched, self.streak, base, old, why)
        side = position({"target_xyxy_conf":target, "track_frames":self.streak})
        if base != "FORWARD":
            self.approaching = False
        elif prior == "FORWARD" and side == "CENTRE" and self.centred >= CONFIRM:
            self.approaching = True
        missing = (self.held or self.approaching) and side in ("NONE", "CHECK")
        self.lost = self.lost + 1 if missing else 0
        request = base == "FORWARD" and side in ("LEFT", "RIGHT")
        passed = False
        if request:
            i = 0 if side == "LEFT" else 2
            passed = (scores[i] >= SIDE_MIN and 100*water[FAR[i]].mean() >= FAR_MIN
                      and near >= 90 and scores[1] >= 75 and far >= 40)
        self.ready = (self.ready + 1 if side == self.last_side else 1) if passed else 0
        self.last_side = side
        if base != "FORWARD":
            action = base
        elif request:
            action = "ALIGN " + side if self.ready >= CONFIRM else "STOP"
        elif self.lost:
            action = "REVIEW" if self.lost >= LOST_LIMIT else "STOP"
        elif prior == "STOP":
            action = "STOP"
        elif side == "CENTRE" and self.centred >= CONFIRM:
            action = "APPROACH"
        elif side == "NONE" and not count:
            action = "PATROL"
        else:
            action = "STOP"
        return dict(target=target, reason=reason, base=base, action=action, side=side, request=request,
                    streak=self.ready, lost=self.lost, hold=self.held, part16=prior,
                    water_pct=[round(float(x),2) for x in scores],
                    far_centre=round(float(far),2), near=round(float(near),2))



class Vision:
    """Separate histories for original and reflected views. Reset at each clip or gap."""
    def __init__(self, water_path, trash_path=None, cpu=False):
        torch.set_num_threads(min(3, torch.get_num_threads()))
        gpu = not cpu and torch.cuda.is_available()
        self.device = torch.device("cuda:0" if gpu else "cpu")
        self.yolo_device = 0 if gpu else "cpu"
        self.water = WaterNet()
        self.water.load_state_dict(torch.load(water_path, map_location="cpu", weights_only=True))
        self.water.to(self.device).eval()
        self.detector = None
        if trash_path is not None:
            if not trash_path.is_file() or trash_path.samefile(water_path):
                raise ValueError("Select the local trained trash detector.")
            from ultralytics import YOLO
            self.detector = YOLO(str(trash_path.resolve()))
            if self.detector.task != "detect" or self.detector.names != {0:"trash"}:
                raise ValueError("Expected a single detection class named trash.")
        self.reset()

    def reset(self):
        self.views = Replay(), Replay()

    def analyse(self, jpeg, saved=None):
        start = time.perf_counter()
        image = Image.open(BytesIO(jpeg))
        if image.format != "JPEG" or image.size != (640,480):
            raise ValueError("Use upright 640 x 480 JPEGs with the original pool camera mount.")
        image = image.convert("RGB")
        mirror = image.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
        mask = segment(self.water,image,self.device)
        reflected = segment(self.water,mirror,self.device)[:,::-1]
        boxes = back = None
        if self.detector is not None:
            boxes = boxes_for_frame(self.detector,image,self.yolo_device)
            back = [(640-r,t,640-l,b,p) for l,t,r,b,p in
                    boxes_for_frame(self.detector,mirror,self.yolo_device)]
        elif saved is None:
            raise ValueError("No detector or saved track.")
        a = self.views[0].step(mask, boxes, saved)
        b = self.views[1].step(reflected, back, saved)
        elapsed = round(1000*(time.perf_counter()-start),2)
        disagree = a["action"] != b["action"]
        choice = "STOP" if disagree or a["action"] == "REVIEW" else a["action"]
        if choice != "STOP" and any(v["base"] not in ("FORWARD",choice) for v in (a,b)):
            raise RuntimeError("A boundary decision was bypassed.")
        if disagree:
            why = "Views disagree. Hold position for review."
        elif a["action"] == "REVIEW":
            why = "Lost target. Review required."
        elif a["base"] != "FORWARD":
            why = a["reason"]
        elif choice == "APPROACH":
            why = "Centred target confirmed in both views."
        elif choice == "PATROL":
            why = "Open-water criteria met. No target selected."
        elif a["request"]:
            why = "Side view confirmed." if a["streak"]>=CONFIRM else "Side clearance not confirmed for three frames."
        else:
            why = "Waiting for a stable target or centre confirmation."
        # Compact bit mask for the dashboard. All decision values use unrounded pixels.
        layer = Image.fromarray(mask & ROI)
        buf = BytesIO()
        layer.save(buf,format="PNG")
        return dict(action=choice, original=a["action"], corrected=b["action"], reason=why,
                    base=a["base"], other_base=b["base"], zones=a["water_pct"], near=a["near"],
                    far=a["far_centre"], side=a["side"], box=a["target"], streak=a["streak"],
                    mask=base64.b64encode(buf.getvalue()).decode("ascii"), ms=elapsed)
