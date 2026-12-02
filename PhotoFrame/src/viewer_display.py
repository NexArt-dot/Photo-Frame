import time
import subprocess
import logging
import os
import random
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Optional, List, Tuple
from datetime import datetime
from PIL import Image, ImageFilter, ImageFile
import numpy as np
import pi3d  # type: ignore
from PhotoFrame import mat_image, get_image_meta
from PhotoFrame.video_streamer import VideoStreamer, VIDEO_EXTENSIONS, VideoFrameExtractor, get_video_info

# supported display modes for display switch
dpms_mode = ("unsupported", "pi", "x_dpms")


# utility functions with no dependency on ViewerDisplay properties
def txt_to_bit(txt):
    txt_map = {"title": 1, "caption": 2, "name": 4, "date": 8, "location": 16, "folder": 32}
    if txt in txt_map:
        return txt_map[txt]
    return 0


def parse_show_text(txt):
    show_text = 0
    txt = txt.lower()
    for txt_key in ("title", "caption", "name", "date", "location", "folder"):
        if txt_key in txt:
            show_text |= txt_to_bit(txt_key)
    return show_text


class ViewerDisplay:
    def __init__(self, config):
        """Initialize viewer display with configuration."""
        # Logging
        self.__logger = logging.getLogger("viewer_display.ViewerDisplay")

        # Basic visual config
        self.__blur_amount = config['blur_amount']
        self.__blur_zoom = config['blur_zoom']
        self.__blur_edges = config['blur_edges']
        self.__edge_alpha = config['edge_alpha']

        # Matting
        self.__mat_images, self.__mat_images_tol = self.__get_mat_image_control_values(config['mat_images'])
        self.__mat_type = config['mat_type']
        self.__outer_mat_color = config['outer_mat_color']
        self.__inner_mat_color = config['inner_mat_color']
        self.__outer_mat_border = config['outer_mat_border']
        self.__inner_mat_border = config['inner_mat_border']
        self.__outer_mat_use_texture = config['outer_mat_use_texture']
        self.__inner_mat_use_texture = config['inner_mat_use_texture']
        self.__mat_resource_folder = os.path.expanduser(config['mat_resource_folder'])

        # Timing and display
        self.__fps = config['fps']
        self.__background = config['background']
        self.__blend_type = {"blend": 0.0, "burn": 1.0, "bump": 2.0}[config['blend_type']]
        self.__font_file = os.path.expanduser(config['font_file'])
        self.__shader = os.path.expanduser(config['shader'])
        self.__show_text_tm = float(config['show_text_tm'])
        self.__show_text_fm = config['show_text_fm']
        self.__show_text_sz = config['show_text_sz']
        self.__show_text = parse_show_text(config['show_text'])
        self.__text_justify = config['text_justify'].upper()
        self.__text_bkg_hgt = config['text_bkg_hgt'] if 0 <= config['text_bkg_hgt'] <= 1 else 0.25
        self.__text_opacity = config['text_opacity']
        self.__text_hgt_offset_pct = config.get('text_hgt_offset_pct', 8.0)
        self.__fit = config['fit']
        self.__video_fit_display = config['video_fit_display']
        self.__video_enable_audio = config.get('video_enable_audio', False)
        self.__geo_suppress_list = config['geo_suppress_list']
        self.__kenburns = config['kenburns']
        if self.__kenburns:
            self.__kb_up = True
            self.__fit = False
            self.__blur_edges = False
        if self.__blur_zoom < 1.0:
            self.__blur_zoom = 1.0
        self.__display_x = int(config['display_x'])
        self.__display_y = int(config['display_y'])
        self.__display_w = None if config['display_w'] is None else int(config['display_w'])
        self.__display_h = None if config['display_h'] is None else int(config['display_h'])
        self.__display_power = int(config['display_power'])
        self.__display_command_lock = threading.Lock()
        self.__display_state = True
        self.__display_state_checked = float('-inf')
        self.__use_sdl2 = config['use_sdl2']
        self.__use_glx = config['use_glx']

        # Runtime state
        self.__alpha = 0.0
        self.__delta_alpha = 1.0
        self.__display = None
        self.__slide = None
        self.__flat_shader = None
        self.__xstep = None
        self.__ystep = None
        self.__textblocks = [None, None]
        self.__text_bkg = None
        self.__sfg = None
        self.__sbg = None
        self.__last_frame_tex = None
        self.__video_path = None
        self.__next_tm = 0.0
        self.__name_tm = 0.0
        self.__in_transition = False
        self.__matter = None
        self.__photo_loader = ThreadPoolExecutor(max_workers=1, thread_name_prefix='photo-preload')
        self.__preloaded_paths = ()
        self.__preloaded_photo = None
        self.__photo_preview = None
        self.__prev_clock_time = None
        self.__clock_overlay = None
        self.__show_clock = config['show_clock']
        self.__clock_justify = config['clock_justify']
        self.__clock_text_sz = config['clock_text_sz']
        self.__clock_format = config['clock_format']
        self.__clock_opacity = config['clock_opacity']
        self.__clock_top_bottom = config['clock_top_bottom']
        self.__clock_wdt_offset_pct = config['clock_wdt_offset_pct']
        self.__clock_hgt_offset_pct = config['clock_hgt_offset_pct']
        self.__image_overlay = None
        self.__prev_overlay_time = None
        self.__video_streamer = None
        self.__video_was_playing = False
        self.__video_start_time = None
        self.__video_expected_end_time = None
        self.__video_end_processed = False  # Track if we just processed a video end
        # For sparse state transition logging
        self.__last_state_log = None

        # Video end monitoring thread - runs independently of controller
        self.__video_monitor_running = True
        self.__video_monitor_thread = None
        self.__start_video_monitor()

        # Allow truncated images to load
        ImageFile.LOAD_TRUNCATED_IMAGES = True

    def __start_video_monitor(self):
        """Start background thread to monitor video end independently of controller"""
        def monitor_video_end():
            import time
            while self.__video_monitor_running:
                try:
                    # Check if video just ended while controller might be stuck
                    if (self.__video_was_playing and
                        not self.is_video_playing() and
                        self.__video_streamer is not None):

                        self.__logger.info("Video monitor detected video end - triggering cleanup")

                        # Reset video state
                        self.__video_was_playing = False
                        self.__video_start_time = None
                        self.__video_expected_end_time = None

                        # Stop video streamer
                        try:
                            if self.__video_streamer:
                                self.__video_streamer.kill()
                                self.__video_streamer = None
                        except Exception as e:
                            self.__logger.debug("Video monitor cleanup error: %s", e)

                        # Force controller to continue by triggering some state change
                        try:
                            self.__logger.info("Video monitor completed cleanup")
                        except Exception as e:
                            self.__logger.debug("Video monitor model advance error: %s", e)

                except Exception as e:
                    self.__logger.debug("Video monitor error: %s", e)

                time.sleep(0.1)  # Check every 100ms

        try:
            import threading
            self.__video_monitor_thread = threading.Thread(target=monitor_video_end, daemon=True)
            self.__video_monitor_thread.start()
            self.__logger.debug("Video end monitor thread started")
        except Exception as e:
            self.__logger.debug("Failed to start video monitor thread: %s", e)

    def clear_textures(self):
        """Clear current textures when file list is reloaded to prevent old content from showing over new videos"""
        self.__logger.debug("Clearing textures due to file list reload")
        try:
            import numpy as _np
            # Create a small black texture to replace current content
            black_array = _np.zeros((8, 8, 3), dtype=_np.uint8)
            black_tex = pi3d.Texture(black_array, blend=False, free_after_load=True)

            # Replace both foreground and background textures with black
            self.__sfg = black_tex
            self.__sbg = black_tex

            # Apply the black textures to the slide
            if self.__slide:
                self.__slide.set_textures([self.__sfg, self.__sbg])
                self.__logger.debug("Applied black textures to clear display")
        except Exception as e:
            self.__logger.debug("Failed to clear textures: %s", e)

    @property
    def display_is_on(self):
        with self.__display_command_lock:
            now = time.monotonic()
            if now - self.__display_state_checked < 5:
                return self.__display_state
            self.__display_state_checked = now
            commands = {
                0: (['vcgencmd', 'display_power'], b'display_power=1'),
                1: (['xset', '-display', ':0', '-q'], b'Monitor is On'),
                2: (['wlr-randr'], b'Enabled: yes'),
            }
            command = commands.get(self.__display_power)
            if command is not None:
                try:
                    output = subprocess.check_output(command[0], timeout=3)
                    self.__display_state = command[1] in output
                except (subprocess.SubprocessError, OSError) as error:
                    self.__logger.debug('Could not query display power: %s', error)
            return self.__display_state

    @display_is_on.setter
    def display_is_on(self, on_off):
        commands = {
            0: ['vcgencmd', 'display_power', '1' if on_off else '0'],
            1: ['xset', '-display', ':0', 'dpms', 'force', 'on' if on_off else 'off'],
            2: ['wlr-randr', '--output', 'HDMI-A-1', '--on' if on_off else '--off'],
        }
        command = commands.get(self.__display_power)
        if command is None:
            self.__logger.warning('Unsupported display power setting: %d', self.__display_power)
            return
        with self.__display_command_lock:
            try:
                subprocess.run(command, timeout=3, check=True)
            except (subprocess.SubprocessError, OSError) as error:
                self.__logger.warning('Could not switch display power: %s', error)
            else:
                self.__display_state = bool(on_off)
                self.__display_state_checked = time.monotonic()

    def set_show_text(self, txt_key=None, val="ON"):
        if txt_key is None:
            self.__show_text = 0  # no arguments signals turning all off
        else:
            bit = txt_to_bit(txt_key)  # convert field name to relevant bit 1,2,4,8,16 etc
            if val == "ON":
                self.__show_text |= bit  # turn it on
            else:  # TODO anything else ok to turn it off?
                bits = 65535 ^ bit
                self.__show_text &= bits  # turn it off

    def text_is_on(self, txt_key):
        return self.__show_text & txt_to_bit(txt_key)

    def reset_name_tm(self, pic=None, paused=None, side=0, pair=False):
        # only extend i.e. if after initial fade in
        if pic is not None and paused is not None:  # text needs to be refreshed
            self.__make_text(pic, paused, side, pair)
        self.__name_tm = max(self.__name_tm, time.time() + self.__show_text_tm)

    def set_brightness(self, val):
        self.__slide.unif[55] = val  # take immediate effect
        if self.__clock_overlay:  # will be set to None if not text
            self.__clock_overlay.sprite.set_alpha(val)
        if self.__image_overlay:
            self.__image_overlay.set_alpha(val)
        for txt in self.__textblocks:  # must be list
            if txt:
                txt.sprite.set_alpha(val)

    def get_brightness(self):
        return round(self.__slide.unif[55], 2)  # this will still give 32/64 bit differences sometimes, as will the float(format()) system # noqa: E501

    def set_matting_images(self, val):  # needs to cope with "true", "ON", 0, "0.2" etc.
        try:
            float_val = float(val)
            if round(float_val, 4) == 0.0:  # pixellish over a 4k monitor
                val = "true"
            if round(float_val, 4) == 1.0:
                val = "false"
        except Exception:  # ignore exceptions, error handling is done in following function
            pass
        self.__mat_images, self.__mat_images_tol = self.__get_mat_image_control_values(val)

    def get_matting_images(self):
        if self.__mat_images and self.__mat_images_tol > 0:
            return self.__mat_images_tol
        elif self.__mat_images and self.__mat_images_tol == -1:
            return 0
        else:
            return 1

    @property
    def clock_is_on(self):
        return self.__show_clock

    @clock_is_on.setter
    def clock_is_on(self, val):
        self.__show_clock = val

    # Concatenate the specified images horizontally. Clip the taller
    # image to the height of the shorter image.
    def __create_image_pair(self, im1, im2):
        sep = 8  # separation between the images
        # scale widest image to same width as narrower to avoid drastic cropping on mismatched images
        if im1.width > im2.width:
            im1 = im1.resize((im2.width, int(im1.height * im2.width / im1.width)), resample=Image.BICUBIC)
        else:
            im2 = im2.resize((im1.width, int(im2.height * im1.width / im2.width)), resample=Image.BICUBIC)
        dst = Image.new('RGB', (im1.width + im2.width + sep, min(im1.height, im2.height)))
        dst.paste(im1, (0, 0))
        dst.paste(im2, (im1.width + sep, 0))
        return dst

    def __orientate_image(self, im, pic):
        ext = os.path.splitext(pic.fname)[1].lower()
        if ext in ('.heif', '.heic'):  # heif and heic images are converted to PIL.Image obects and are alway in correct orienation # noqa: E501
            return im
        orientation = pic.orientation
        if orientation == 2:
            im = im.transpose(Image.FLIP_LEFT_RIGHT)
        elif orientation == 3:
            im = im.transpose(Image.ROTATE_180)  # rotations are clockwise
        elif orientation == 4:
            im = im.transpose(Image.FLIP_TOP_BOTTOM)
        elif orientation == 5:
            im = im.transpose(Image.FLIP_LEFT_RIGHT).transpose(Image.ROTATE_90)
        elif orientation == 6:
            im = im.transpose(Image.ROTATE_270)
        elif orientation == 7:
            im = im.transpose(Image.FLIP_LEFT_RIGHT).transpose(Image.ROTATE_270)
        elif orientation == 8:
            im = im.transpose(Image.ROTATE_90)
        return im

    def __get_mat_image_control_values(self, mat_images_value):
        on = True
        val = 0.01
        org_val = str(mat_images_value).lower()
        if org_val in ('true', 'yes', 'on'):
            val = -1
        elif org_val in ('false', 'no', 'off'):
            on = False
        else:
            try:
                val = float(org_val)
            except Exception:
                self.__logger.warning("Invalid value for config option 'mat_images'. Using default.")
        return (on, val)

    def __get_aspect_diff(self, screen_size, image_size):
        screen_aspect = screen_size[0] / screen_size[1]
        image_aspect = image_size[0] / image_size[1]

        if screen_aspect > image_aspect:
            diff_aspect = 1 - (image_aspect / screen_aspect)
        else:
            diff_aspect = 1 - (screen_aspect / image_aspect)
        return (screen_aspect, image_aspect, diff_aspect)

    def preload_photos(self, paths):
        """Decode at most one upcoming slide off the display thread."""
        if not paths or any(
            not path or os.path.splitext(path)[1].lower() in VIDEO_EXTENSIONS for path in paths
        ):
            return
        if self.__preloaded_photo is not None and not self.__preloaded_photo.done():
            return
        self.__preloaded_paths = paths
        size = (self.__display.width, self.__display.height)
        self.__preloaded_photo = self.__photo_loader.submit(self.__decode_photos, paths, size)

    @staticmethod
    def __read_photo(path, size, *, prefetch=False):
        edge = min(4096, max(1280, 2 * max(size))) if size else 4096
        with Image.open(path) as image:
            if image.format == 'JPEG' and max(image.size) > edge:
                # JPEG reduces in powers of two. Ask for the screen resolution
                # so the decoder can choose the nearest size that still covers it.
                ratio = (max(size) if size else edge) / max(image.size)
                image.draft(image.mode, tuple(max(1, round(dimension * ratio)) for dimension in image.size))
            if prefetch and image.width * image.height > 16_000_000:
                return None
            image.thumbnail((edge, edge), Image.Resampling.LANCZOS, reducing_gap=2.0)
            return image.copy() if image.mode in ('RGB', 'RGBA') else image.convert('RGB')

    def __decode_photos(self, paths, size):
        decoded = []
        for path in paths:
            try:
                modified = os.path.getmtime(path)
                image = self.__read_photo(path, size, prefetch=True)
                if image is None:
                    return None
                decoded.append((modified, image))
            except Exception:
                self.__logger.debug('Photo preload failed for %s', path, exc_info=True)
                return None
        return decoded

    def __take_preloaded_photos(self, pics):
        paths = tuple(pic.fname for pic in pics if pic is not None)
        if paths != self.__preloaded_paths or self.__preloaded_photo is None:
            return None
        future = self.__preloaded_photo
        self.__preloaded_photo = None
        self.__preloaded_paths = ()
        decoded = future.result()
        if decoded is None or any(
            modified != pic.last_modified
            for (modified, _image), pic in zip(decoded, (pic for pic in pics if pic is not None))
        ):
            return None
        self.__logger.debug('Using preloaded photos: %s', paths)
        return [image for _modified, image in decoded]

    def get_photo_preview(self):
        return self.__photo_preview

    def __tex_load(self, pics, size=None):  # noqa: C901
        try:
            preloaded = self.__take_preloaded_photos(pics)
            self.__logger.debug(f"loading images: {pics[0].fname} {pics[1].fname if pics[1] else ''}")
            if self.__mat_images and self.__matter is None:
                self.__matter = mat_image.MatImage(
                    display_size=(self.__display.width, self.__display.height),
                    resource_folder=self.__mat_resource_folder,
                    mat_type=self.__mat_type,
                    outer_mat_color=self.__outer_mat_color,
                    inner_mat_color=self.__inner_mat_color,
                    outer_mat_border=self.__outer_mat_border,
                    inner_mat_border=self.__inner_mat_border,
                    outer_mat_use_texture=self.__outer_mat_use_texture,
                    inner_mat_use_texture=self.__inner_mat_use_texture,
                    fit=self.__fit)
            elif self.__mat_images and self.__matter is not None:
                self.__matter.fit = self.__fit  # update in case fit was toggled at runtime

            # Load the image(s) and correct their orientation as necessary
            if pics[0]:
                self.__logger.debug("Loading image: %s", pics[0].fname)
                im = preloaded[0] if preloaded else self.__read_photo(pics[0].fname, size)
                if im is None:
                    self.__logger.warning("Failed to load image object for: %s", pics[0].fname)
                    return None
                self.__logger.debug("Image loaded successfully: %s, size=%s", pics[0].fname, im.size)
                if pics[0].orientation != 1:
                    im = self.__orientate_image(im, pics[0])

            if pics[1]:
                im2 = preloaded[1] if preloaded else self.__read_photo(pics[1].fname, size)
                if im2 is None:
                    return None
                if pics[1].orientation != 1:
                    im2 = self.__orientate_image(im2, pics[1])

            screen_aspect, image_aspect, diff_aspect = self.__get_aspect_diff(size, im.size)

            if self.__mat_images and diff_aspect > self.__mat_images_tol:
                if self.__mat_type == 'random':
                    self.__matter.mat_type = random.choice(['float', 'float_polaroid', 'float_color_wrap', 'single_bevel'])
                if not pics[1]:
                    im = self.__matter.mat_image((im,))
                else:
                    im = self.__matter.mat_image((im, im2))
            else:
                if pics[1]:  # i.e portrait pair
                    im = self.__create_image_pair(im, im2)

            (w, h) = im.size
            screen_aspect, image_aspect, diff_aspect = self.__get_aspect_diff(size, im.size)

            if self.__blur_edges and size:
                if diff_aspect > 0.01:
                    (sc_b, sc_f) = (size[1] / im.size[1], size[0] / im.size[0])
                    if screen_aspect > image_aspect:
                        (sc_b, sc_f) = (sc_f, sc_b)  # swap round
                    (w, h) = (round(size[0] / sc_b / self.__blur_zoom), round(size[1] / sc_b / self.__blur_zoom))
                    (x, y) = (round(0.5 * (im.size[0] - w)), round(0.5 * (im.size[1] - h)))
                    box = (x, y, x + w, y + h)
                    blr_sz = [int(x * 512 / size[0]) for x in size]
                    im_b = im.resize(size, resample=0, box=box).resize(blr_sz)
                    im_b = im_b.filter(ImageFilter.GaussianBlur(self.__blur_amount))
                    im_b = im_b.resize(size, resample=Image.BICUBIC)
                    im_b.putalpha(round(255 * self.__edge_alpha))  # to apply the same EDGE_ALPHA as the no blur method.
                    im = im.resize([int(x * sc_f) for x in im.size], resample=Image.BICUBIC)
                    """resize can use Image.LANCZOS (alias for Image.ANTIALIAS) for resampling
                    for better rendering of high-contranst diagonal lines. NB downscaled large
                    images are rescaled near the start of this try block if w or h > max_dimension
                    so those lines might need changing too.
                    """
                    im_b.paste(im, box=(round(0.5 * (im_b.size[0] - im.size[0])),
                                        round(0.5 * (im_b.size[1] - im.size[1]))))
                    im = im_b  # have to do this as paste applies in place
            tex = pi3d.Texture(im, blend=True, m_repeat=True, free_after_load=True)
            self.__photo_preview = (pics[0].fname, im)
            self.__logger.debug("Successfully created texture for image: %s, texture size=%dx%d", pics[0].fname, tex.ix, tex.iy)
        except Exception as e:
            self.__logger.warning("Can't create tex from file: \"%s\" or \"%s\"", pics[0].fname, pics[1])
            self.__logger.warning("Cause: %s", e)
            tex = None
            # raise # only re-raise errors here while debugging
        return tex

    def __make_text(self, pic, paused, side=0, pair=False):  # noqa: C901
        # if side 0 and pair False then this is a full width text and put into
        # __textblocks[0] otherwise it is half width and put into __textblocks[position]
        info_strings = []
        if pic is not None and (self.__show_text > 0 or paused):  # was SHOW_TEXT_TM > 0.0
            # Suppress filename/metadata overlay for the no-pictures placeholder image
            if os.path.basename(pic.fname) == 'no_pictures.jpg':
                return None
            if (self.__show_text & 1) == 1 and pic.title is not None:  # title
                info_strings.append(pic.title)
            if (self.__show_text & 2) == 2 and pic.caption is not None:  # caption
                info_strings.append(pic.caption)
            if (self.__show_text & 4) == 4:  # name
                info_strings.append(os.path.basename(pic.fname))
            if (self.__show_text & 8) == 8 and pic.exif_datetime > 0:  # date
                fdt = time.strftime(self.__show_text_fm, time.localtime(pic.exif_datetime))
                info_strings.append(fdt)
            if (self.__show_text & 16) == 16 and pic.location is not None:  # location
                location = pic.location
                # search for and remove substrings from the location text
                if self.__geo_suppress_list is not None:
                    for part in self.__geo_suppress_list:
                        location = location.replace(part, "")
                    # remove any redundant concatination strings once the substrings have been removed
                    location = location.replace(" ,", "")
                    # remove any trailing commas or spaces from the location
                    location = location.strip(", ")
                info_strings.append(location)  # TODO need to sanitize and check longer than 0 for real
            if (self.__show_text & 32) == 32:  # folder
                # Use folder_name if available, otherwise extract from path
                folder_name = getattr(pic, 'folder_name', None)
                if folder_name:
                    info_strings.append(os.path.basename(folder_name))
                else:
                    info_strings.append(os.path.basename(os.path.dirname(pic.fname)))
            if paused:
                info_strings.append("PAUSED")
        final_string = " • ".join(info_strings)

        block = None
        if len(final_string) > 0:
            if side == 0 and not pair:
                c_rng = self.__display.width - 100  # range for x loc from L to R justified
            else:
                c_rng = self.__display.width * 0.5 - 100  # range for x loc from L to R justified
            opacity = int(255 * float(self.__text_opacity) * self.get_brightness())
            block = pi3d.FixedString(self.__font_file, final_string, shadow_radius=3, font_size=self.__show_text_sz,
                                     shader=self.__flat_shader, justify=self.__text_justify, width=c_rng,
                                     color=(255, 255, 255, opacity))
            adj_x = (c_rng - block.sprite.width) // 2  # half amount of space outside sprite
            if self.__text_justify == "L":
                adj_x *= -1
            elif self.__text_justify == "C":
                adj_x = 0
            if side == 0 and not pair:  # i.e. full width
                x = adj_x
            else:
                x = adj_x + int(self.__display.width * 0.25 * (-1.0 if side == 0 else 1.0))
            # Calculate y position - move text up by configured offset
            y_original = (block.sprite.height - self.__display.height + self.__show_text_sz) // 2
            text_offset = int(self.__display.height * self.__text_hgt_offset_pct / 100)
            y = y_original + text_offset  # Positive offset moves text up, negative moves down
            block.sprite.position(x, y, 0.1)
            # Set initial alpha to 0 for proper fade in effect
            block.sprite.set_alpha(0.0)
        if side == 0:
            self.__textblocks[1] = None
        self.__textblocks[side] = block

    def __draw_clock(self):
        current_time = datetime.now().strftime(self.__clock_format)

        # --- Only rebuild the FixedString containing the time valud if the time string has changed.
        #     With the default H:M display, this will only rebuild once each minute. Note however,
        #     time strings containing a "seconds" component will rebuild once per second.
        if current_time != self.__prev_clock_time:
            # Calculate width and height offsets based on percents from configuration.yaml
            wdt_offset = int(self.__display.width * self.__clock_wdt_offset_pct / 100)
            hgt_offset = int(self.__display.height * self.__clock_hgt_offset_pct / 100)
            width = self.__display.width - wdt_offset
            # check if /dev/shm/clock.txt exists, if so add it to current_time
            clock_text = current_time
            if os.path.isfile("/dev/shm/clock.txt"):
                with open("/dev/shm/clock.txt", "r") as f:
                    clock_text = f.read()
                    clock_text = f"{current_time}\n{clock_text}"
            opacity = int(255 * float(self.__clock_opacity))
            self.__clock_overlay = pi3d.FixedString(self.__font_file, clock_text, font_size=self.__clock_text_sz,
                                                    shader=self.__flat_shader, width=width, shadow_radius=3,
                                                    justify=self.__clock_justify, color=(255, 255, 255, opacity))
            self.__clock_overlay.sprite.set_alpha(self.get_brightness())
            x = (width - self.__clock_overlay.sprite.width) // 2
            if self.__clock_justify == "L":
                x *= -1
            elif self.__clock_justify == "C":
                x = 0
            y = (self.__display.height
                 - self.__clock_overlay.sprite.height
                 + self.__clock_text_sz * 0.5
                 - hgt_offset
                 ) // 2
            # Handle whether to draw the clock at top or bottom
            if self.__clock_top_bottom == "B":
                y *= -1
            self.__clock_overlay.sprite.position(x, y, 0.1)
            self.__prev_clock_time = current_time

        if self.__clock_overlay:
            self.__clock_overlay.sprite.draw()

    def __draw_overlay(self):
        # Very simple function pasting the overlay_file below over the main picture but beneath
        # the clock and the image info text. The user must make the image transparent as needed
        # and the correct aspect ratio for the screen. The image will be scaled to the screen size
        overlay_file = "/dev/shm/overlay.png"  # TODO make this user configurable?
        if not os.path.isfile(overlay_file):  # empty file used as flag to return early
            self.__image_overlay = None
            return
        change_time = os.path.getmtime(overlay_file)
        if self.__prev_overlay_time is None or self.__prev_overlay_time < change_time:  # load Texture
            self.__prev_overlay_time = change_time
            overlay_texture = pi3d.Texture(overlay_file,
                                           blend=False,  # TODO check generally OK with blend=False
                                           free_after_load=True,
                                           mipmap=False)
            self.__image_overlay = pi3d.Sprite(w=self.__display.width,
                                               h=self.__display.height,
                                               z=4.1)  # just behind text_bkg
            self.__image_overlay.set_draw_details(self.__flat_shader, [overlay_texture])
            self.__image_overlay.set_alpha(self.get_brightness())
        if self.__image_overlay is not None:  # shouldn't be possible to get here otherwise, but just in case!
            self.__image_overlay.draw()

    @property
    def display_width(self):
        return self.__display.width

    @property
    def display_height(self):
        return self.__display.height

    def is_in_transition(self):
        return self.__in_transition

    def is_fading(self):
        return self.__sfg is not None and self.__alpha < 1.0

    def slideshow_start(self):
        self.__display = pi3d.Display.create(
            x=self.__display_x, y=self.__display_y,
            w=self.__display_w, h=self.__display_h, frames_per_second=self.__fps,
            display_config=pi3d.DISPLAY_CONFIG_HIDE_CURSOR | pi3d.DISPLAY_CONFIG_NO_FRAME,
            background=self.__background, use_glx=self.__use_glx,
            use_sdl2=self.__use_sdl2)
        # DISPLAY_CONFIG_HIDE_CURSOR is unreliable on Wayland – hide cursor via pysdl2 directly
        # (same SDL2 instance that pi3d uses internally)
        try:
            import sdl2
            sdl2.SDL_ShowCursor(sdl2.SDL_DISABLE)
        except Exception as e:
            self.__logger.warning("Could not hide mouse cursor via sdl2: %s", e)
        camera = pi3d.Camera(is_3d=False)
        shader = pi3d.Shader(self.__shader)
        self.__slide = pi3d.Sprite(camera=camera, w=self.__display.width, h=self.__display.height, z=5.0)
        self.__slide.set_shader(shader)
        self.__slide.unif[47] = self.__edge_alpha
        self.__slide.unif[54] = float(self.__blend_type)
        self.__slide.unif[55] = 1.0  # brightness
        self.__textblocks = [None, None]
        self.__flat_shader = pi3d.Shader("uv_flat")

        if self.__text_bkg_hgt:
            bkg_hgt = int(min(self.__display.width, self.__display.height) * self.__text_bkg_hgt)
            text_bkg_array = np.zeros((bkg_hgt, 1, 4), dtype=np.uint8)
            text_bkg_array[:, :, 3] = np.linspace(0, 120, bkg_hgt).reshape(-1, 1)
            text_bkg_tex = pi3d.Texture(text_bkg_array, blend=True, mipmap=False, free_after_load=True)
            self.__text_bkg = pi3d.Sprite(w=self.__display.width,
                                          h=bkg_hgt, y=-int(self.__display.height) // 2 + bkg_hgt // 2, z=4.0)
            self.__text_bkg.set_draw_details(self.__flat_shader, [text_bkg_tex])

    def __load_video_frames(self, video_path: str) -> Optional[tuple[pi3d.Texture, pi3d.Texture]]:
        """
        Load the first and last frames of a video and create textures.

        Parameters:
        -----------
        video_path : str
            The path to the video file.

        Returns:
        --------
        Optional[tuple[pi3d.Texture, pi3d.Texture]]
            A tuple containing textures for the first and last frames, or None if loading fails.
        """
        try:
            self.__logger.debug("Loading video frames: %s", video_path)
            extractor = VideoFrameExtractor(
                video_path, self.__display.width, self.__display.height, fit_display=self.__video_fit_display
            )
            frames = extractor.get_first_and_last_frames()
            if frames is not None:
                frame_first, frame_last = frames
                # Create textures for the first and last frames
                first_frame_tex = pi3d.Texture(frame_first, blend=True, m_repeat=True, free_after_load=True)
                last_frame_tex = pi3d.Texture(frame_last, blend=True, m_repeat=True, free_after_load=True)
                return first_frame_tex, last_frame_tex
            else:
                self.__logger.warning("Failed to retrieve frames from video: %s", video_path)
                return None
        except Exception as e:
            self.__logger.warning("Can't create video textures from file: %s", video_path)
            self.__logger.warning("Cause: %s", e)
            return None

    def slideshow_is_running(self, pics: Optional[List[Optional[get_image_meta.GetImageMeta]]] = None,
                             time_delay: float = 200.0, fade_time: float = 10.0,
                             paused: bool = False) -> Tuple[bool, bool, bool]:
        """
        Handles the slideshow logic, including transitioning between images or videos.

        Parameters:
        -----------
        pics : Optional[List[Optional[get_image_meta.GetImageMeta]]], optional
            A list of pictures to display. The first item in the list is the primary image or video.
        time_delay : float, optional
            The time in seconds to display each image or video before transitioning to the next.
        fade_time : float, optional
            The duration of the fade transition between images or videos.
        paused : bool, optional
            If True, pauses the slideshow.

        Returns:
        --------
        Tuple[bool, bool, bool]
            A tuple containing:
            - Whether the slideshow loop is running.
            - Whether to skip the current image.
            - Whether a video is currently playing.
        """
        loop_running = self.__display.loop_running()
        self.__logger.debug("slideshow_is_running called: pics=%s paused=%s", "None" if pics is None else "not-None", paused)

        # Sparse state transition logging (avoid flooding log each frame)
        try:
            cur_state = (
                bool(self.__video_streamer and self.__video_streamer.player_alive()),
                self.is_video_playing(),
                self.__video_was_playing,
                None if self.__video_expected_end_time is None else round(self.__video_expected_end_time - time.time(), 1),
                bool(self.__video_streamer and hasattr(self.__video_streamer, '_is_playing') and self.__video_streamer._is_playing)
            )
            if cur_state != self.__last_state_log:
                self.__logger.info("VIDSTATE alive=%s playing=%s was=%s t_rem=%s _is_playing=%s", *cur_state)
                self.__last_state_log = cur_state
        except Exception:
            pass

        # if video is playing, handle watchdog then return to controller
        video_playing = False
        if self.is_video_playing():
            # Extra safety: if player process died but playing flag stuck True, treat as ended
            if self.__video_streamer and not self.__video_streamer.player_alive():
                self.__logger.warning("Video streamer process not alive while playing flag True. Forcing end.")
            else:
            # Watchdog: known duration
                if self.__video_expected_end_time is not None:
                    if time.time() > self.__video_expected_end_time + 2.0:  # 2s grace
                        self.__logger.warning("Video watchdog: expected end passed, forcing stop")
                        try:
                            self.stop_video()
                        except Exception as e:
                            self.__logger.debug("Watchdog force stop error: %s", e)
                    else:
                        self.pause_video(paused)
                        video_playing = True
                        self.__logger.debug("Setting __video_was_playing=True (known duration path)")
                        self.__video_was_playing = True
                        return (loop_running, False, video_playing)
                else:
                    # Unknown duration fallback 10 min limit
                    if self.__video_start_time and (time.time() - self.__video_start_time) > 600:
                        self.__logger.warning("Video watchdog: 600s fallback exceeded, forcing stop")
                        try:
                            self.stop_video()
                        except Exception:
                            pass
                    else:
                        self.pause_video(paused)
                        video_playing = True
                        self.__logger.debug("Setting __video_was_playing=True (unknown duration path)")
                        self.__video_was_playing = True
                        return (loop_running, False, video_playing)

        # Continue with normal processing if pics is not None or if we need to process video frames
        tm = time.time()

        # Detekovat okamžik právě skončeného videa - kontrolovat i když video_streamer existuje ale není alive
        # DŮLEŽITÉ: Tato detekce musí běžet vždy, i když pics is None!
        video_just_ended = False
        current_video_playing = self.is_video_playing()
        self.__logger.debug("Video end detection: __video_was_playing=%s current_video_playing=%s __video_streamer=%s",
                          self.__video_was_playing, current_video_playing, self.__video_streamer is not None)

        if self.__video_was_playing and not current_video_playing:
            video_just_ended = True
            self.__logger.debug("Video end detected via is_video_playing check")
            # Okamžitě resetovat flag, aby se tato detekce neopakovala
            self.__video_was_playing = False
        elif self.__video_streamer and self.__video_was_playing and not self.__video_streamer.player_alive():
            video_just_ended = True
            self.__logger.debug("Video end detected via player_alive check")
            # Okamžitě resetovat flag, aby se tato detekce neopakovala
            self.__video_was_playing = False

        if video_just_ended:
            # Video právě skončilo – zobrazit last frame pokud máme, resetovat čas pro další položku
            self.__logger.info("Video ended detected in viewer_display")

            # Set flag to prevent immediate re-entering video playing state
            self.__video_end_processed = True

            # Zajistit, že po skončení videa je obrazovka vyplněna vhodnou texturou
            last_frame_applied = False
            if self.__last_frame_tex is not None:
                try:
                    self.__sbg = self.__sfg
                    self.__sfg = self.__last_frame_tex
                    self.__slide.set_textures([self.__sfg, self.__sbg])
                    self.__logger.debug("Applied last frame texture after video end")
                    last_frame_applied = True
                except Exception as e:
                    self.__logger.debug("Failed to set last frame texture: %s", e)

            # Pokud se nepodařilo aplikovat last frame, vytvoříme černou texturu pro vyplnění mezery
            if not last_frame_applied:
                try:
                    import numpy as _np
                    # Vytvořit černou texturu místo prázdné obrazovky
                    black_array = _np.zeros((64, 64, 3), dtype=_np.uint8)
                    black_tex = pi3d.Texture(black_array, blend=False, free_after_load=True)
                    self.__sbg = self.__sfg
                    self.__sfg = black_tex
                    self.__slide.set_textures([self.__sfg, self.__sbg])
                    self.__logger.debug("Applied black placeholder after video end")
                except Exception as e:
                    self.__logger.debug("Failed to create black placeholder: %s", e)

            # Reset video stavu
            self.__video_start_time = None
            self.__video_expected_end_time = None

            # Zastavit video streamer kompletně
            try:
                if self.__video_streamer:
                    self.__logger.debug("Stopping video streamer after end detection")
                    self.__video_streamer.kill()
                    self.__video_streamer = None
            except Exception as e:
                self.__logger.debug("Error stopping video streamer: %s", e)

            # Signalizovat controlleru okamžitý přechod nastavením návratových hodnot
            self.__logger.info("Video end processed - controller should advance to next item")
            # Force návrat s skip_image=True pro okamžité pokračování
            return (loop_running, True, False)  # skip_image=True forces controller advance

        photo_started = False
        if pics is not None:
            self.stop_video()
            if pics[0] and os.path.splitext(pics[0].fname)[1].lower() in VIDEO_EXTENSIONS:
                self.__video_path = pics[0].fname

                # Enhanced logging pro AVI soubory
                if self.__video_path.lower().endswith('.avi'):
                    self.__logger.info("Processing AVI file: %s", self.__video_path)
                    # Zkontrolovat dostupnost souboru
                    if not os.path.exists(self.__video_path):
                        self.__logger.error("AVI file not found: %s", self.__video_path)
                        return True, True, self.is_in_transition()

                    file_size = os.path.getsize(self.__video_path)
                    self.__logger.debug("AVI file size: %d bytes", file_size)

                # RYCHLÝ START VIDEA BEZ ČEKÁNÍ NA EXTRAKCI RÁMKŮ
                # 1) Vložit okamžitě černý placeholder aby nezůstal viset předchozí obrázek
                try:
                    import numpy as _np
                    if self.__sfg is not None:  # pouze pokud existuje dřívější textura, jinak prostě nahradíme později
                        _black_tex = pi3d.Texture(_np.zeros((8, 8, 3), dtype=_np.uint8), blend=False, free_after_load=True)
                        (self.__sbg, self.__sfg) = (self.__sfg, _black_tex)
                        if self.__sfg and self.__sbg:
                            # aktualizace textur sprite hned
                            self.__slide.set_textures([self.__sfg, self.__sbg])
                            # Odstraněno loop_once() volání - způsobovalo nekonečnou rekurzi
                except Exception as _e:
                    self.__logger.debug("Black placeholder failed: %s", _e)

                # 2) Spustit přehrávání videa okamžitě
                self.__logger.debug("Immediate video start (no preframe wait): %s", self.__video_path)
                self.start_video(self.__video_path)
                video_playing = True  # očekáváme start
                # Nastavit čas další změny (video si převezme řízení)
                self.__next_tm = tm + time_delay
                # Nastavit watchdog metadata
                try:
                    self.__video_start_time = time.time()
                    self.__video_end_processed = False  # Reset flag when starting new video
                    info = get_video_info(self.__video_path)
                    if info and getattr(info, 'duration', 0) > 0:
                        dur = min(max(info.duration, 0), 4 * 3600)  # clamp
                        self.__video_expected_end_time = self.__video_start_time + dur
                    else:
                        self.__video_expected_end_time = None
                except Exception as e:
                    self.__logger.debug("Watchdog metadata error: %s", e)
                    self.__video_expected_end_time = None

                # 3) Asynchronně načíst první/poslední frame (neblokuje UI)
                def _bg_extract_frames(path):
                    try:
                        textures = self.__load_video_frames(path)
                        if textures is not None:
                            first_tex, last_tex = textures
                            # Uložit last frame texturu pro případné použití
                            self.__last_frame_tex = last_tex
                            # Pokud video ještě běží a placeholder je stále černý, nahradit přední texturu prvním frame
                            # (Nepřerušovat přehrávání, jen pro případ že VLC start trvá déle)
                            if self.is_video_playing() and first_tex is not None:
                                try:
                                    self.__sbg = self.__sfg
                                    self.__sfg = first_tex
                                    self.__slide.set_textures([self.__sfg, self.__sbg])
                                except Exception as e2:
                                    self.__logger.debug("Deferred first frame apply failed: %s", e2)
                        else:
                            self.__logger.debug("Deferred frame extraction returned None")
                    except Exception as e:
                        self.__logger.debug("Deferred frame extraction error: %s", e)
                try:
                    import threading as _threading
                    _threading.Thread(target=_bg_extract_frames, args=(self.__video_path,), daemon=True).start()
                except Exception as _e:
                    self.__logger.debug("Couldn't start background frame extraction: %s", _e)

                # Přeskočit zbytek image větve
                new_sfg = None
            else:
                # Pro obrázky - standardní logika
                new_sfg = self.__tex_load(pics, (self.__display.width, self.__display.height))
                if new_sfg is None:
                    self.__logger.warning("Skipping image due to loading failure")
                    return (loop_running, True, False)

                (self.__sbg, self.__sfg) = (self.__sfg, new_sfg)
                photo_started = True

            self.__alpha = 0.0
            if fade_time > 0.5:
                self.__delta_alpha = 1.0 / (self.__fps * fade_time)  # delta alpha
            else:
                self.__delta_alpha = 1.0  # else jump alpha from 0 to 1 in one frame
            # set the file name as the description
            if self.__show_text_tm > 0.0:
                # Set timer BEFORE creating text so fade effect starts immediately
                self.__name_tm = time.time() + self.__show_text_tm
                for i, pic in enumerate(pics):
                    self.__make_text(pic, paused, i, pics[1] is not None)  # send even if pic is None to clear previous text
            else:  # could have a NO IMAGES selected and being drawn
                for block in range(2):
                    self.__textblocks[block] = None

            if self.__sbg is None:  # first time through
                self.__sbg = self.__sfg

            # Pouze pro obrázky - pro video se slide textura už nastavila výše
            if not (pics[0] and os.path.splitext(pics[0].fname)[1].lower() in VIDEO_EXTENSIONS):
                self.__slide.set_textures([self.__sfg, self.__sbg])
                self.__slide.unif[45:47] = self.__slide.unif[42:44]  # transfer front width and height factors to back
                self.__slide.unif[51:53] = self.__slide.unif[48:50]  # transfer front width and height offsets
                wh_rat = (self.__display.width * self.__sfg.iy) / (self.__display.height * self.__sfg.ix)
                if (wh_rat > 1.0 and self.__fit) or (wh_rat <= 1.0 and not self.__fit):
                    sz1, sz2, os1, os2 = 42, 43, 48, 49
                else:
                    sz1, sz2, os1, os2 = 43, 42, 49, 48
                    wh_rat = 1.0 / wh_rat
                self.__slide.unif[sz1] = wh_rat
                self.__slide.unif[sz2] = 1.0
                self.__slide.unif[os1] = (wh_rat - 1.0) * 0.5
                self.__slide.unif[os2] = 0.0
                # When fit=True without blur_edges, show transparent (black) bars instead of mirrored texture
                if self.__fit and not self.__blur_edges:
                    self.__slide.unif[47] = 0.0
                else:
                    self.__slide.unif[47] = self.__edge_alpha
                if self.__kenburns:
                    self.__xstep, self.__ystep = (self.__slide.unif[i] * 2.0 / (time_delay - fade_time) for i in (48, 49))
                    self.__slide.unif[48] = 0.0
                    self.__slide.unif[49] = 0.0
            else:
                # Pro video soubory nastavit slide s video frame texturou
                self.__slide.set_textures([self.__sfg, self.__sbg])
                # Pro video nepoužívat kenburns efekt
                self.__slide.unif[42] = 1.0  # front width factor
                self.__slide.unif[43] = 1.0  # front height factor
                self.__slide.unif[48] = 0.0  # front width offset
                self.__slide.unif[49] = 0.0  # front height offset

        if self.__kenburns and self.__alpha >= 1.0:
            t_factor = time_delay - fade_time - self.__next_tm + tm
            # add exponentially smoothed tweening in case of timing delays etc. to avoid 'jumps'
            self.__slide.unif[48] = self.__slide.unif[48] * 0.95 + self.__xstep * t_factor * 0.05
            self.__slide.unif[49] = self.__slide.unif[49] * 0.95 + self.__ystep * t_factor * 0.05

        if self.__alpha < 1.0:  # transition is happening
            self.__alpha += self.__delta_alpha
            if self.__alpha > 1.0:
                self.__alpha = 1.0
            self.__slide.unif[44] = self.__alpha * self.__alpha * (3.0 - 2.0 * self.__alpha)

        if (self.__next_tm - tm) < 5.0 or self.__alpha < 1.0:
            self.__in_transition = True  # set __in_transition True a few seconds *before* end of previous slide
        else:  # no transition effect safe to update database, resuffle etc
            self.__in_transition = False
            # Video streaming is already started when loading the video file
            # No need to start it again here

        skip_image = False  # can add possible reasons to skip image below here

        # Always try to draw the slide - protection only if it fails
        try:
            if self.__slide is not None:
                self.__slide.draw()
            else:
                self.__logger.warning("No slide to draw - using placeholder")
                self._show_no_image()
        except (AttributeError, AssertionError) as e:
            self.__logger.warning("Failed to draw slide: %s", e)
            # Only show placeholder on draw failure
            self._show_no_image()

        if photo_started:
            self.__next_tm = time.time() + time_delay

        self.__draw_overlay()
        if self.clock_is_on:
            self.__draw_clock()

        if self.__alpha >= 1.0 and tm < self.__name_tm:
            # this sets alpha for the TextBlock from 0 to 1 then back to 0
            if self.__show_text_tm > 0:
                # Calculate progress: 0 = start of display, 1 = end of display
                dt = 1.0 - (self.__name_tm - tm) / self.__show_text_tm
            else:
                dt = 1
            if dt > 0.995:
                dt = 1  # ensure that calculated alpha value fully reaches 0 (TODO: Improve!)

            # Much slower fade with separate control for fade in and fade out
            fade_duration = self.__show_text_tm / 2.5  # Total fade time is 2/5 of display time - much longer

            if dt < fade_duration / self.__show_text_tm:
                # Fade in phase - slow appearance
                fade_progress = dt / (fade_duration / self.__show_text_tm)
                alpha = fade_progress
            elif dt > 1.0 - (fade_duration / self.__show_text_tm):
                # Fade out phase - slow disappearance
                fade_progress = (1.0 - dt) / (fade_duration / self.__show_text_tm)
                alpha = fade_progress
            else:
                # Visible phase - fully opaque
                alpha = 1.0

            alpha = max(0.0, min(1.0, alpha))

            # if we have text, set it's current alpha value to fade in/out
            for block in self.__textblocks:
                if block is not None:
                    block.sprite.set_alpha(alpha)

            # if we have a text background to render (and we currently have text), set its alpha and draw it
            if self.__text_bkg_hgt and any(block is not None for block in self.__textblocks):  # only draw background if text there # noqa: E501
                self.__text_bkg.set_alpha(alpha)
                self.__text_bkg.draw()

            for block in self.__textblocks:
                if block is not None:
                    block.sprite.draw()
        return (loop_running, skip_image, video_playing)  # now returns tuple with skip image flag and video_time added

    def stop_video(self):
        """
        Stops the video playback if a video is currently playing.

        This method stops the video stream and ensures that the video playback
        is halted. It does nothing if no video streamer is active.
        """
        if self.__video_streamer is not None:
            self.__video_streamer.stop()

    def start_video(self, video_path: str):
        """
        Starts video playback for the given video file.

        Parameters:
        -----------
        video_path : str
            The path to the video file to play.
        """
        try:
            self.__logger.debug("Initializing video streamer for: %s", video_path)

            # Vždy vytvořit nový video streamer pro každý video soubor
            if self.__video_streamer is not None:
                self.__video_streamer.kill()
                self.__video_streamer = None

            # Zjistit formát videa
            is_avi = video_path.lower().endswith('.avi')

            # Vytvořit nový video streamer
            self.__logger.debug("Initializing video streamer for: %s", video_path)
            self.__video_streamer = VideoStreamer(
                self.__display_x, self.__display_y,
                self.__display.width, self.__display.height,
                None,  # Nepředávat video_path do konstruktoru, spustíme jej explicitně
                fit_display=self.__video_fit_display,
                enable_audio=self.__video_enable_audio
            )

            # Zkrácená inicializační prodleva (delší čekání řeší VideoStreamer.play smyčka)
            import time
            time.sleep(0.1 if not is_avi else 0.2)

            # Před přehráváním AVI vypnout slide
            if is_avi:
                self.__logger.debug("AVI video detected, special handling enabled")
                # Zde můžeme přidat speciální handling pro AVI

            # Spustit video
            if self.__video_streamer is not None:
                self.__video_streamer.play(video_path)
                self.__logger.info("Video playback started: %s", video_path)

                # Pro AVI přidat extra čekání pro zajištění viditelnosti
                if is_avi:
                    time.sleep(0.5)

            else:
                self.__logger.error("Failed to initialize VideoStreamer")

        except Exception as e:
            self.__logger.error("Failed to start video playback for %s: %s", video_path, e)
            self.__video_streamer = None

    def is_video_playing(self) -> bool:
        """
        Checks if a video is currently playing.

        Returns:
        --------
        bool
            True if a video is playing, False otherwise.
        """
        if self.__video_streamer is not None:
            # Extra check: if process not alive, definitely not playing
            if not self.__video_streamer.player_alive():
                return False
            return self.__video_streamer.is_playing()
        return False

    def pause_video(self, do_pause: bool):
        """
        Pauses or resumes the video playback.

        Parameters:
        -----------
        do_pause : bool
            If True, pauses the video. If False, resumes the video playback.
        """
        if self.__video_streamer is not None:
            self.__video_streamer.pause(do_pause)

    def slideshow_stop(self):
        if self.__preloaded_photo is not None:
            self.__preloaded_photo.cancel()
        self.__photo_loader.shutdown(wait=False)
        if self.__video_streamer is not None:
            self.__video_streamer.kill()
        self.__display.destroy()

    def _show_no_image(self):
        """Show a black placeholder when video texture loading fails."""
        try:
            import numpy as np
            # Create black placeholder texture
            black_tex = pi3d.Texture(np.zeros((64, 64, 3), dtype=np.uint8), blend=False, free_after_load=True)
            if self.__slide is not None:
                self.__slide.set_textures([black_tex])
                self.__logger.debug("Applied black placeholder for failed video texture")
        except Exception as e:
            self.__logger.warning("Failed to create black placeholder: %s", e)
