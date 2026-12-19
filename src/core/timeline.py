"""工程时间以音频采样帧为准。片头仅在成片坐标中生效，逐帧从绝对位置换算。"""
from dataclasses import dataclass


@dataclass(frozen=True)
class Timeline:
    rate: int = 48000
    fps: int = 30
    intro: float = 0.

    def __post_init__(self):
        if not (self.rate > 0 and self.fps > 0 and self.intro >= 0):
            raise ValueError("无效的采样率、帧率或片头时长")

    def sample(self, seconds):
        return round(seconds*self.rate)

    @property
    def origin(self):
        return self.sample(self.intro)

    def seconds(self, sample):
        return (sample-self.origin)/self.rate

    def video_sample(self, frame):
        return round(frame*self.rate/self.fps)

    def frames(self, duration):
        return ((self.sample(duration)+self.origin)*self.fps+self.rate-1)//self.rate

    def subtitle(self, seconds):
        return round((self.sample(seconds)+self.origin)*100/self.rate)

