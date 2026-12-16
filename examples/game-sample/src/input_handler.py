"""키 입력을 가속·조향 값으로 바꾼다."""
from dataclasses import dataclass


@dataclass
class Controls:
    throttle: float = 0.0  # -1.0(후진) ~ 1.0(전진)
    steer: float = 0.0     # -1.0(왼쪽) ~ 1.0(오른쪽)


KEYMAP = {
    "up": ("throttle", 1.0),
    "down": ("throttle", -1.0),
    "left": ("steer", -1.0),
    "right": ("steer", 1.0),
}


def read_controls(pressed: set[str]) -> Controls:
    """눌린 키 집합을 Controls 하나로 합친다. 반대 방향 키를 같이 누르면 0이 된다."""
    c = Controls()
    for key in pressed:
        if key in KEYMAP:
            field, value = KEYMAP[key]
            setattr(c, field, getattr(c, field) + value)
    c.throttle = max(-1.0, min(1.0, c.throttle))
    c.steer = max(-1.0, min(1.0, c.steer))
    return c
