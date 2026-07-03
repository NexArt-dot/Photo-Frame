"""
video_streamer.py

This module provides classes for video processing and playback.

Classes:
--------
1. VideoFrameExtractor:
    - Extracts the first and last frames of a video.
    - Processes video frames to fit display dimensions.

2. VideoStreamer:
    - Streams video using VLC and SDL2.
    - Provides functionality for video playback, including play, stop, and kill operations.

Dependencies:
-------------
- VLC (vlc): For video playback.
- SDL2 (sdl2): For creating a video playback window.
- NumPy (np): For handling video frame data.
- PIL (Pillow): For image processing.
- subprocess: For running external commands (FFmpeg and FFprobe).
"""
import sys
import threading
from typing import Optional, Tuple, cast
from datetime import datetime
import json
import logging
import subprocess
import os
import time
import numpy as np
from PIL import Image

from .video_metadata import VideoMetadata

VIDEO_EXTENSIONS = ['.mp4', '.mkv', '.flv', '.mov', '.avi', '.webm', '.hevc', '.wmv', '.m4v', '.3gp', '.asf']

_image_file_lock = threading.Lock()


def get_video_info(video_path: str) -> VideoMetadata:
    """Retrieves metadata about the video file using FFprobe."""
    logger = logging.getLogger("get_video_info")
    start_time = time.time()
    
    # Přidat debug logging pro AVI soubory
    if video_path.lower().endswith('.avi'):
        logger.info("Processing AVI file: %s", video_path)
    
    try:
        cmd = [
            "ffprobe", "-v", "error",
            "-select_streams", "v:0",
            "-show_entries", "stream=width,height,display_aspect_ratio,duration",
            "-show_entries", "format=duration",
            "-of", "json"
        ]
        
        # Pro AVI soubory přidat speciální parametry
        if video_path.lower().endswith('.avi'):
            cmd.extend(["-fflags", "+genpts", "-avoid_negative_ts", "make_zero"])
        
        cmd.append(video_path)
        
        result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, check=True)
        info = json.loads(result.stdout)
        
        # Speciální handling pro AVI soubory bez stream info
        if video_path.lower().endswith('.avi') and not info.get("streams"):
            logger.warning("AVI file has no stream information, using fallback")
            return VideoMetadata(640, 480, "1:1", 30.0, 0)
        
        stream = info["streams"][0]
        width = stream.get("width", 0)
        height = stream.get("height", 0)
        sample_aspect_ratio = stream.get("sample_aspect_ratio", "1:1")

        # Get rotation
        rotation = 0
        for item in stream.get("side_data_list", []):
            if "rotation" in item:
                rotation = int(item["rotation"])
                break

        # Get metadata from format
        format_sec = info.get("format", {})

        # Get duration from stream or format
        # Default duration to 0.0 if not found
        duration = 0.0
        duration = (
            float(stream.get("duration", 0)) or
            float(format_sec.get("duration", 0)) or
            duration
        )

        # Get metadata from format tags
        tags = format_sec.get("tags", {})
        stream_tags = stream.get("tags", {})

        # Extract metadata fields
        title = tags.get("title")
        caption = (
            tags.get("caption") or
            tags.get("description") or
            tags.get("comment") or
            tags.get("com.apple.quicktime.description")
        )

        # Extract creation date
        creation_date = None
        date_str = tags.get("creation_time")
        if date_str:
            try:
                creation_date = datetime.strptime(date_str, "%Y-%m-%dT%H:%M:%S.%fZ")
            except ValueError:
                try:
                    creation_date = datetime.strptime(date_str, "%Y-%m-%d %H:%M:%S")
                except ValueError:
                    logger.warning("Could not parse creation date: %s", date_str)

        # Fall back to file creation time if no metadata date available
        if creation_date is None:
            try:
                file_ctime = os.path.getctime(video_path)
                creation_date = datetime.fromtimestamp(file_ctime)
                logger.debug("Using file creation time: %s", creation_date)
            except OSError as e:
                logger.warning("Could not get file creation time: %s", e)

        # Extract GPS coordinates
        gps_coords = None
        loc_str = (
            tags.get("location") or
            tags.get("location-eng") or
            tags.get("com.apple.quicktime.location.ISO6709")
        )
        if loc_str:
            try:
                # Parse ISO6709 format: ±DD.DDDD±DDD.DDDD+HHH.HHH/
                if '/' in loc_str:
                    # Split at each sign and remove trailing slash
                    parts = loc_str.strip('/').replace('+', ' +').replace('-', ' -').split()
                    if len(parts) >= 2:  # At least latitude and longitude
                        lat = float(parts[0])
                        lon = float(parts[1])
                        gps_coords = (lat, lon)
            except ValueError:
                logger.warning("Could not parse GPS coordinates: %s", loc_str)

        # --- Additional fields extraction ---
        # Try to extract from stream_tags, fallback to None if not present
        f_number = stream_tags.get("f_number")
        make = (
            stream_tags.get("make") or
            tags.get("com.apple.quicktime.make")
        )
        model = (
            stream_tags.get("model") or
            tags.get("com.apple.quicktime.model")
        )
        lens = stream_tags.get("lens")
        iso = stream_tags.get("iso_speed")
        exposure_time = stream_tags.get("exposure_time")
        focal_length = stream_tags.get("focal_length")
        rating = stream_tags.get("rating")
        # tags field (IPTC) is not standard in video, but try to get from format tags
        iptc_tags = tags.get("keywords") or tags.get("tags")

        metadata = VideoMetadata(
            width=width,
            height=height,
            sample_aspect_ratio=sample_aspect_ratio,
            duration=duration,
            rotation=rotation,
            title=title,
            caption=caption,
            creation_date=creation_date,
            gps_coords=gps_coords,
            f_number=f_number,
            make=make,
            model=model,
            exposure_time=exposure_time,
            iso=iso,
            focal_length=focal_length,
            rating=rating,
            lens=lens,
            tags=iptc_tags,
        )

        elapsed = time.time() - start_time
        logger.debug("Video metadata extraction for %s took %.3f seconds", video_path, elapsed)
        logger.debug("Video metadata: %s", {
            'dimensions': f"{metadata.width}x{metadata.height}",
            'duration': f"{metadata.duration:.1f}s",
            'rotation': metadata.rotation,
            'title': metadata.title,
            'caption': metadata.caption,
            'creation_date': metadata.creation_date,
            'gps': metadata.gps_coords,
            'f_number': metadata.f_number,
            'make': metadata.make,
            'model': metadata.model,
            'lens': metadata.lens,
            'iso': metadata.iso,
            'exposure_time': metadata.exposure_time,
            'focal_length': metadata.focal_length,
            'rating': metadata.rating,
            'tags': metadata.tags,
        })
        return metadata
    except (subprocess.CalledProcessError, KeyError, ValueError, IndexError, TypeError) as e:
        elapsed = time.time() - start_time
        logger.warning("Failed to retrieve video metadata in %.3f seconds: %s", elapsed, e)
        
        # Fallback pro AVI soubory
        if video_path.lower().endswith('.avi'):
            logger.info("Using AVI fallback metadata")
            return VideoMetadata(640, 480, "1:1", 30.0, 0)
        
        return VideoMetadata(0, 0, "1:1", 0.0, 0)


class VideoFrameExtractor:
    """
    A class to extract the first and last frames of a video and process them.

    Attributes:
    -----------
    video_path : str
        The path to the video file.
    display_width : int
        The width of the display.
    display_height : int
        The height of the display.
    fit_display : bool
        Whether to resize frames to fit the display dimensions.
    logger : logging.Logger
        Logger for debugging and error messages.
    """

    def __init__(self, video_path: str, display_width: int, display_height: int,
                 fit_display: bool = False) -> None:
        """
        Initializes the VideoFrameExtractor.

        Parameters:
        -----------
        video_path : str
            The path to the video file.
        display_width : int
            The width of the display.
        display_height : int
            The height of the display.
        fit_display : bool, optional
            Whether to resize frames to fit the display dimensions. Defaults to False.
        """
        self.video_path = video_path
        self.display_width = display_width
        self.display_height = display_height
        self.fit_display = fit_display
        self.logger = logging.getLogger("VideoFrameExtractor")

    def _scale_frame(self, frame: Image.Image) -> Image.Image:
        """
        Scale the frame to fit the display without distortion and add black bars if necessary.

        Parameters:
        -----------
        frame : Image.Image
            The video frame as a Pillow Image object.

        Returns:
        --------
        Image.Image
            The scaled frame with black bars added if necessary.
        """
        frame_width, frame_height = frame.size
        aspect_ratio_frame = frame_width / frame_height
        aspect_ratio_display = self.display_width / self.display_height

        if aspect_ratio_frame > aspect_ratio_display:
            # Fit to width
            new_width = self.display_width
            new_height = int(self.display_width / aspect_ratio_frame)
        else:
            # Fit to height
            new_height = self.display_height
            new_width = int(self.display_height * aspect_ratio_frame)

        # Resize the frame
        resized_frame = frame.resize((new_width, new_height), resample=Image.Resampling.BICUBIC)

        # Create a black canvas with display dimensions
        canvas = Image.new("RGB", (self.display_width, self.display_height), "black")

        # Center the resized frame on the canvas
        x_offset = (self.display_width - new_width) // 2
        y_offset = (self.display_height - new_height) // 2
        canvas.paste(resized_frame, (x_offset, y_offset))

        return canvas

    def _process_video_frame(self, frame: Image.Image) -> Image.Image:
        """
        Process a video frame by resizing or scaling it.

        Parameters:
        -----------
        frame : Image.Image
            The video frame as a Pillow Image object.

        Returns:
        --------
        Image.Image
            The processed frame.
        """
        width, height = frame.size
        if self.fit_display:
            if width != self.display_width or height != self.display_height:
                frame = frame.resize((self.display_width, self.display_height),
                                     resample=Image.Resampling.BICUBIC)
        elif width != self.display_width or height != self.display_height:
            frame = self._scale_frame(frame)
        return frame

    def _get_frame_as_numpy(self, dimensions: Tuple[int, int],
                            seek_time: float) -> Optional[np.ndarray]:
        """Retrieve a frame from the video at a specific time."""
        start_time = time.time()
        try:
            cmd = [
                "ffmpeg",
                "-ss", str(seek_time) if seek_time else "0",
                "-i", self.video_path,
                "-vframes", "1",
                "-f", "image2pipe",
                "-pix_fmt", "rgb24",
                "-vcodec", "rawvideo"
            ]
            
            # AVI specifické opce
            if self.video_path.lower().endswith('.avi'):
                cmd.extend(["-avoid_negative_ts", "make_zero"])
                self.logger.debug("Using AVI-specific FFmpeg options")
            
            cmd.append("-")
            
            # Run ffmpeg and capture output - kratší timeout pro AVI
            # Kratší timeout pro AVI soubory kvůli možným problémům s XviD
            timeout = 5.0 if self.video_path.lower().endswith('.avi') else 30.0
            process = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     check=True, timeout=timeout)

            # Convert raw bytes to numpy array
            width, height = dimensions
            frame = np.frombuffer(process.stdout, dtype=np.uint8).reshape((height, width, 3))

            return frame
        except Exception as e:
            elapsed = time.time() - start_time
            self.logger.warning("Failed to retrieve video frame in %.3f seconds: %s", elapsed, e)
            
            # AVI fallback metoda
            if self.video_path.lower().endswith('.avi'):
                return self._get_avi_frame_fallback(dimensions, seek_time)
            return None

    def _get_avi_frame_fallback(self, dimensions: Tuple[int, int], seek_time: float) -> Optional[np.ndarray]:
        """Fallback method for extracting frames from problematic AVI files."""
        try:
            self.logger.debug("Trying AVI fallback frame extraction")
            # Jednodušší příkaz bez seek_time pro problematické AVI
            cmd = [
                "ffmpeg", "-i", self.video_path,
                "-vframes", "1", "-f", "image2pipe",
                "-pix_fmt", "rgb24", "-vcodec", "rawvideo", "-"
            ]
            process = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, 
                                     check=True, timeout=5.0)  # Velmi krátký timeout
            
            width, height = dimensions
            if len(process.stdout) == width * height * 3:
                frame = np.frombuffer(process.stdout, dtype=np.uint8).reshape((height, width, 3))
                return frame
            else:
                self.logger.warning("AVI fallback: unexpected frame data size")
                return None
                
        except Exception as e:
            self.logger.warning("AVI fallback also failed: %s", e)
            # Pokud ani fallback nefunguje, vrátit černý obrázek
            width, height = dimensions
            return np.zeros((height, width, 3), dtype=np.uint8)
            width, height = dimensions
            frame = np.frombuffer(process.stdout, dtype=np.uint8).reshape((height, width, 3))
            self.logger.debug("AVI fallback frame extraction successful")
            return frame
        except Exception as e:
            self.logger.error("AVI fallback frame extraction failed: %s", e)
            return None

    def _apply_sample_aspect_ratio(self, image: Image.Image, sar: str) -> Image.Image:
        """
        If sample_aspect_ratio is not 1:1, scale the image accordingly.
        """
        if sar and sar != "1:1":
            try:
                num_str, den_str = sar.split(":")
                num = float(num_str)
                den = float(den_str)
                if num > 0 and den > 0 and num != den:
                    width, height = image.size
                    new_width = int(round(width * num / den))
                    image = image.resize((new_width, height), resample=Image.Resampling.BICUBIC)
            except (ValueError, AttributeError, TypeError) as e:
                self.logger.warning("Could not apply sample_aspect_ratio %s: %s", sar, e)
        return image

    def get_first_and_last_frames(self) -> Optional[Tuple[Image.Image, Image.Image]]:
        """Retrieve the first and last frames of the video as Pillow Image objects.
        Cache frames in memory only - do not save .frame files to disk.
        """
        # Získat metadata videa
        metadata = get_video_info(self.video_path)
        if metadata.width == 0 or metadata.height == 0:
            self.logger.error("Error: Invalid video dimensions.")
            return None
        if metadata.duration == 0:
            self.logger.error("Error: Invalid video duration.")
            return None
        if metadata.rotation not in [0, 90, -90, 180, -180, 270, -270]:
            self.logger.error("Error: Invalid video rotation.")
            return None

        # Extrahovat snímky přímo bez ukládání na disk
        first_frame = self._get_frame_as_numpy(metadata.dimensions, 0)
        last_frame = self._get_frame_as_numpy(metadata.dimensions, metadata.duration - 0.1)

        sar = getattr(metadata, "sample_aspect_ratio", "1:1")

        if first_frame is not None and last_frame is not None:
            first_image = Image.fromarray(first_frame)
            last_image = Image.fromarray(last_frame)
            # Apply sample_aspect_ratio scaling if needed
            first_image = self._apply_sample_aspect_ratio(first_image, sar)
            last_image = self._apply_sample_aspect_ratio(last_image, sar)
            
            # Zpracovat snímky bez ukládání na disk
            first_image = self._process_video_frame(first_image)
            last_image = self._process_video_frame(last_image)
            return first_image, last_image

        self.logger.error("Failed to retrieve frames")
        return None

        # If not available, extract and save them
        metadata = get_video_info(self.video_path)
        if metadata.width == 0 or metadata.height == 0:
            self.logger.error("Error: Invalid video dimensions.")
            return None
        if metadata.duration == 0:
            self.logger.error("Error: Invalid video duration.")
            return None
        if metadata.rotation not in [0, 90, -90, 180, -180, 270, -270]:
            self.logger.error("Error: Invalid video rotation.")
            return None

        first_frame = self._get_frame_as_numpy(metadata.dimensions, 0)
        last_frame = self._get_frame_as_numpy(metadata.dimensions, metadata.duration - 0.1)

        sar = getattr(metadata, "sample_aspect_ratio", "1:1")

        if first_frame is not None and last_frame is not None:

            first_image = Image.fromarray(first_frame)
            last_image = Image.fromarray(last_frame)
            # Apply sample_aspect_ratio scaling if needed
            first_image = self._apply_sample_aspect_ratio(first_image, sar)
            last_image = self._apply_sample_aspect_ratio(last_image, sar)
            # save as JPEG
            try:
                with _image_file_lock:
                    first_image.save(first_path, format="JPEG")
                    last_image.save(last_path, format="JPEG")
            except (OSError, IOError, ValueError) as e:
                self.logger.warning("Could not save frames: %s", e)

            first_image = self._process_video_frame(first_image)
            last_image = self._process_video_frame(last_image)
            return first_image, last_image

        self.logger.error("Failed to retrieve frames seconds")
        return None

    @staticmethod
    def get_first_frame_as_image(video_path: str) -> Optional[Image.Image]:
        """
        Retrieve the first frame of a video as an unscaled Pillow Image object.
        Extract frame directly from video without using cached .frame files.

        Args:
            video_path (str): The file path to the video.

        Returns:
            Optional[Image.Image]: The first frame of the video as a Pillow Image
            object if successful, or None if the frame could not be loaded.
        """
        try:
            # Použít FFmpeg pro extrakci prvního snímku přímo
            cmd = [
                "ffmpeg",
                "-i", video_path,
                "-vframes", "1",
                "-f", "image2pipe",
                "-pix_fmt", "rgb24",
                "-vcodec", "rawvideo"
            ]
            
            # AVI specifické opce
            if video_path.lower().endswith('.avi'):
                cmd.extend(["-avoid_negative_ts", "make_zero"])
                
            cmd.append("-")
            
            result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            
            if result.returncode == 0 and result.stdout:
                # Získat rozměry videa
                metadata = get_video_info(video_path)
                if metadata.width > 0 and metadata.height > 0:
                    frame_data = np.frombuffer(result.stdout, dtype=np.uint8)
                    if len(frame_data) == metadata.width * metadata.height * 3:
                        frame = frame_data.reshape((metadata.height, metadata.width, 3))
                        return Image.fromarray(frame)
            
        except Exception as e:
            logging.getLogger("VideoFrameExtractor").warning("Could not extract frame from video: %s", e)
        
        return None


class VideoStreamer:
    """
    A class for streaming video using an external player process.
    Communicates with video_player.py via stdin/stdout pipes.
    """

    def __init__(self, x: int, y: int, w: int, h: int, video_path: Optional[str] = None,
                 fit_display: bool = False, enable_audio: bool = False) -> None:
        self.__logger = logging.getLogger("video_streamer")
        self.__logger.debug("Initializing VideoStreamer")
        
        # Uložit hodnoty pro opětovné použití
        self.x = x
        self.y = y
        self.w = w
        self.h = h
        self.fit_display = fit_display
        self.enable_audio = enable_audio

        self._proc = None
        self._proc_stdin = None
        self._proc_stdout = None
        self._is_playing = False
        self._proc_stderr = None
        self._stderr_thread = None
        self._state_thread = None

        # Determine log level name for child process
        log_level = logging.getLevelName(self.__logger.getEffectiveLevel())
        if isinstance(log_level, int):
            # getLevelName returns int if unknown, fallback to INFO
            log_level = "INFO"
        log_level_str = str(log_level).lower()

        # Start the external player process
        cmd = [
            sys.executable,
            os.path.join(os.path.dirname(__file__), "video_player.py"),
            "--x", str(x), "--y", str(y), "--w", str(w), "--h", str(h),
            "--log_level", log_level_str
        ]
        if fit_display:
            cmd.append("--fit_display")
        if enable_audio:
            cmd.append("--enable_audio")
        
        try:
            self._proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                bufsize=1,
                universal_newlines=True
            )
            self._proc_stdin = self._proc.stdin
            self._proc_stdout = self._proc.stdout
            self._proc_stderr = self._proc.stderr

            # Start a thread to listen for state updates from the player
            self._state_thread = threading.Thread(target=self._listen_state, daemon=True)
            self._state_thread.start()

            # Start a thread to listen for stderr output from the player
            self._stderr_thread = threading.Thread(target=self._listen_stderr, daemon=True)
            self._stderr_thread.start()
            
            # Dát procesu čas na inicializaci
            time.sleep(0.5)
        except Exception as e:
            self.__logger.error(f"Failed to start video player process: {e}")
            self._proc = None

        if video_path is not None:
            self.play(video_path)

    def player_alive(self) -> bool:
        """
        Check if the external player process is still running.

        Returns:
        --------
        bool
            True if the player process is running, False otherwise.
        """
        if self._proc is None or self._proc.poll() is not None:
            self.__logger.debug("Player process is not alive.")
            self._proc = None
            self._proc_stdin = None
            self._proc_stdout = None
            self._is_playing = False
            return False
        return True

    def _send_command(self, command: str) -> None:
        if self._proc_stdin:
            try:
                self._proc_stdin.write(command + "\n")
                self._proc_stdin.flush()
            except (BrokenPipeError, OSError) as e:
                self.__logger.error("Player process is not alive: %s", e)
                self._proc_stdin = None

    def _listen_state(self):
        if not self._proc_stdout:
            return
        for line in self._proc_stdout:
            line = line.strip()
            self.__logger.debug("Video player state update: %s", line)
            if line == "STATE:PLAYING":
                self._is_playing = True
                # Přidat dodatečnou kontrolu při přehrávání AVI
                if hasattr(self, '_current_video') and self._current_video and self._current_video.lower().endswith('.avi'):
                    self.__logger.debug("AVI video started playing, ensuring visibility")
                    # Poslat explicitní příkaz pro zajištění viditelnosti AVI
                    self._send_command("ensure_avi_visibility")
            elif line == "STATE:ENDED":
                self.__logger.info("Video ended - setting _is_playing to False")
                self._is_playing = False

    def _listen_stderr(self):
        if not self._proc_stderr:
            return
        for line in self._proc_stderr:
            self.__logger.debug("[player] %s", line.strip())

    def play(self, video_path: Optional[str]) -> None:
        """
        Starts video playback by loading the specified video file.

        Parameters:
        -----------
        video_path : Optional[str]
            The file path to the video to be played. If None or the file does not exist,
            an error is logged and playback does not start.
        """
        if video_path is None:
            self.__logger.error("Error: No video path provided.")
            return
        if not os.path.exists(video_path):
            self.__logger.error("Error: File '%s' not found.", video_path)
            return
        
        # Uložit aktuální video pro pozdější reference
        self._current_video = video_path
        
        # Zjistit formát videa
        is_avi = video_path.lower().endswith('.avi')
        
        # Ukončit stávající proces, pokud existuje
        if self._proc is not None:
            self.__logger.debug("Killing existing player process")
            try:
                self._proc.terminate()
                self._proc.wait(timeout=1.0)
            except (subprocess.TimeoutExpired, Exception) as e:
                self.__logger.debug(f"Error terminating process: {e}")
                try:
                    self._proc.kill()
                except Exception:
                    pass
            self._proc = None
            self._proc_stdin = None
            self._proc_stdout = None
            self._proc_stderr = None

        # Minimalizované zpoždění před restartem přehrávače (nižší latence přepnutí)
        sleep_time = 0.2 if is_avi else 0.1
        time.sleep(sleep_time)
        
        # Spustit nový proces pro video přehrávač s rozšířenými parametry
        try:
            # Determine log level name for child process
            log_level = logging.getLevelName(self.__logger.getEffectiveLevel())
            if isinstance(log_level, int):
                # getLevelName returns int if unknown, fallback to INFO
                log_level = "INFO"
            log_level_str = str(log_level).lower()

            # Start the external player process with enhanced Z-index
            cmd = [
                sys.executable,
                os.path.join(os.path.dirname(__file__), "video_player.py"),
                "--x", str(self.x), 
                "--y", str(self.y), 
                "--w", str(self.w), 
                "--h", str(self.h),
                "--log_level", log_level_str
            ]
            if self.fit_display:
                cmd.append("--fit_display")
                self.__logger.debug("Enabling fit_display for optimal video scaling")
            if self.enable_audio:
                cmd.append("--enable_audio")
                self.__logger.debug("Enabling audio for video playback")
                
            self.__logger.debug(f"Starting player process with command: {' '.join(cmd)}")
            
            # Vyčistit potenciální blokující procesy před spuštěním nového
            os.system("killall -9 vlc 2>/dev/null || true")
            os.system("killall -9 cvlc 2>/dev/null || true")
            time.sleep(1.0)
            
            # Vyčistit potenciální proměnné prostředí, které by mohly ovlivnit VLC
            custom_env = os.environ.copy()
            # Explicitně nastavit DISPLAY proměnnou
            if "DISPLAY" not in custom_env:
                custom_env["DISPLAY"] = ":0"
                
            # Přidat podporu pro Wayland, pokud je detekován
            if "WAYLAND_DISPLAY" in custom_env:
                self.__logger.debug("Detected Wayland display: %s", custom_env["WAYLAND_DISPLAY"])
                custom_env["QT_QPA_PLATFORM"] = "wayland"
                custom_env["SDL_VIDEODRIVER"] = "wayland,x11"
                
            # Spustit proces s vlastním prostředím
            self._proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                bufsize=1,
                universal_newlines=True,
                start_new_session=True,  # Použít novou session
                env=custom_env  # Předat upravené prostředí
            )
            self._proc_stdin = self._proc.stdin
            self._proc_stdout = self._proc.stdout
            self._proc_stderr = self._proc.stderr

            # Start a thread to listen for state updates from the player
            self._state_thread = threading.Thread(target=self._listen_state, daemon=True)
            self._state_thread.start()

            # Start a thread to listen for stderr output from the player
            self._stderr_thread = threading.Thread(target=self._listen_stderr, daemon=True)
            self._stderr_thread.start()
            
            # Zbytečné dlouhé čekání odstraněno – spolehne se na smyčku níže čekající na STATE:PLAYING
            
            # Nejprve zkontrolujeme, zda je soubor přístupný a validní
            self.__logger.info("Loading video file: %s", video_path)
            
            # Zkontrolovat specifické formáty
            is_avi = video_path.lower().endswith('.avi')
            if is_avi:
                self.__logger.info("AVI file detected, using enhanced compatibility mode")
                # Přidat speciální pre-processing pro AVI soubory
                try:
                    # Zkontrolovat platnost AVI souboru před přehráváním
                    cmd = [
                        "ffprobe", "-v", "error",
                        "-select_streams", "v:0",
                        "-show_entries", "stream=codec_name",
                        "-of", "json",
                        video_path
                    ]
                    result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                      text=True, timeout=5)
                    
                    # Zalogovat informace o kodeku
                    if result.returncode == 0:
                        self.__logger.debug("AVI codec information: %s", result.stdout)
                except Exception as e:
                    self.__logger.warning("Error checking AVI codec: %s", e)
            
            # Poslat příkaz pro načtení videa s příznakem formátu
            # Použít quotes pro soubory s mezerami
            import shlex
            if is_avi:
                self._send_command(f"load_avi {shlex.quote(video_path)}")
            else:
                self._send_command(f"load {shlex.quote(video_path)}")

            # Počkat na spuštění přehrávání s kratším (stále bezpečným) timeoutem
            # Longer timeout for network/NAS files (resolve symlinks first)
            try:
                real_path = os.path.realpath(video_path)
            except Exception:
                real_path = video_path
            if real_path.startswith('/mnt/') or real_path.startswith('/home/pi/mnt/'):
                timeout = 30  # seconds for network/NFS/SMB files
                self.__logger.debug("Using extended timeout for network file: %d seconds", timeout)
            else:
                timeout = 10  # seconds for local files
            start_time = time.time()
            try:
                self.__logger.info("Waiting for video playback to start...")
                checks = 0
                while not self.is_playing():
                    if not self.player_alive():
                        self.__logger.error("Player process died during initialization")
                        return
                        
                    if time.time() - start_time > timeout:
                        # Raise exception if player fails to start in time
                        raise RuntimeError(f"Video player did not start within {timeout} seconds")
                    time.sleep(0.1)
                    checks += 1
                    if checks % 10 == 0:  # každou sekundu
                        self.__logger.debug("Still waiting for video playback... (%.1f seconds)", time.time() - start_time)
            except RuntimeError as e:
                self.__logger.error("Exception during video player start: %s", e)
                self.kill()
                return
            elapsed = time.time() - start_time
            self.__logger.info("Video player started in %.3f seconds.", elapsed)
        except Exception as e:
            self.__logger.error(f"Failed to initialize video player: {e}")
            if self._proc is not None:
                try:
                    self._proc.terminate()
                except Exception:
                    pass
                self._proc = None

    def is_playing(self) -> bool:
        """
        Checks if a video is currently playing.

        Returns:
        --------
        bool
            True if the video is playing, False otherwise.
        """
        result = self._is_playing and self.player_alive()
        self.__logger.debug("is_playing: _is_playing=%s player_alive=%s -> %s", 
                          self._is_playing, self.player_alive(), result)
        return result

    def pause(self, do_pause: bool) -> None:
        """
        Pauses or resumes video playback by sending the appropriate
        command to the external player process.
        """
        if do_pause:
            self._send_command("pause")
        else:
            self._send_command("resume")

    def stop(self) -> None:
        """
        Stops video playback by sending a stop command to the external player process.
        """
        self._send_command("stop")
        timeout = 5  # seconds
        start_time = time.time()
        while self.is_playing():
            if time.time() - start_time > timeout:
                self.__logger.error("Timeout: Video did not stop within %d seconds. Kill player.", timeout)
                self.__logger.debug("Killing player process due to timeout.")
                self.kill()
                break
            time.sleep(0.1)

    def kill(self) -> None:
        """
        Stops video playback and terminates the external player process.
        """
        self.__logger.debug("Killing player process")
        if self._proc:
            self._proc.terminate()
            try:
                self._proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self._proc.kill()
        self._proc = None
        self._proc_stdin = None
        self._proc_stdout = None
        self._is_playing = False
