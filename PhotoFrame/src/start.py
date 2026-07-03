import logging
from logging.handlers import RotatingFileHandler
import argparse
import os
import locale
import sys
from shutil import copytree

from PhotoFrame import model, viewer_display, controller, __version__

PHOTOFRAME_DATA_DIR = 'PhotoFrame_data'


def copy_files(pkgdir, dest, target):
    try:
        fullpath = os.path.join(pkgdir,  target)
        destination = os.path.join(dest,  PHOTOFRAME_DATA_DIR)
        destination = os.path.join(destination,  target)
        copytree(fullpath,  destination)
    except Exception:
        raise


def create_config(root):
    fullpath_root = os.path.join(root,  PHOTOFRAME_DATA_DIR)
    fullpath = os.path.join(fullpath_root, 'config')
    source = os.path.join(fullpath, 'configuration_example.yaml')
    destination = os.path.join(fullpath, 'configuration.yaml')
    run_start = os.path.join(fullpath_root, 'run_start.py')  # TODO for work-around on RPi4

    try:
        with open(source, "r") as file:
            filedata = file.read()

        print("This will configure ", destination)
        print("To keep default, just hit enter")

        # replace all paths with selected PhotoFrame_data path
        filedata = filedata.replace("~/PhotoFrame/PhotoFrame_data", fullpath_root)

        # pic_dir
        pic_dir = input("Enter picture directory [~/PhotoFrame/Pictures]: ")
        if pic_dir == "":
            pic_dir = "~/PhotoFrame/Pictures"  # convert to absolute path too for work-around on RPi4 running as root
        pic_dir = os.path.expanduser(pic_dir)
        filedata = filedata.replace("~/PhotoFrame/Pictures", pic_dir)

        # locale
        lan, enc = locale.getlocale()
        if not lan:
            (lan, enc) = ("en_US", "utf8")
        param = input("Enter locale [" + lan + "." + enc + "]: ") or (lan + "." + enc)
        filedata = filedata.replace("en_US.utf8", param)

        with open(destination, "w") as file:
            file.write(filedata)

        with open(run_start, "w") as file:  # TODO work-around for RPi4
            file.write("from PhotoFrame import start\nstart.main()\n")
    except Exception:
        raise


def check_packages(packages):
    for package in packages:
        try:
            if package == 'ninepatch':
                import ninepatch  # noqa: F401
                print(package, ': installed, but no version info')
            else:
                print(package, ': ', __import__(package).__version__)
        except ImportError:
            print(package, ': Not found!')


def main():
    _log_dir = os.path.expanduser('~/PhotoFrame/PhotoFrame_logs')
    os.makedirs(_log_dir, exist_ok=True)
    _log_file = os.path.join(_log_dir, 'PhotoFrame.log')
    _handler = RotatingFileHandler(_log_file, maxBytes=5 * 1024 * 1024, backupCount=3, encoding='utf-8')
    _handler.setFormatter(logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s'))
    logging.basicConfig(handlers=[_handler], level=logging.INFO)
    logger = logging.getLogger("start.py")
    logger.info('starting %s', sys.argv)

    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group()
    group.add_argument("-i", "--initialize",
                       help="creates standard file structure for PhotoFrame in destination directory",
                       metavar=('DESTINATION_DIRECTORY'))
    group.add_argument("-v", "--version", help="print version information",
                       action="store_true")
    group.add_argument("configfile", nargs='?', help="/path/to/configuration.yaml")
    args = parser.parse_args()
    if args.initialize:
        if os.geteuid() == 0:
            print("Don't run the initialize step with sudo. It might put the files in the wrong place!")
            return
        pkgdir = sys.modules['PhotoFrame'].__path__[0]
        try:
            dest = os.path.abspath(os.path.expanduser(args.initialize))
            copy_files(pkgdir, dest, 'html')
            copy_files(pkgdir, dest, 'config')
            copy_files(pkgdir, dest, 'data')
            create_config(dest)
            print('created {}/PhotoFrame_data'.format(dest))
        except Exception as e:
            print("Can't copy files to: ", args.initialize, ". Reason: ", e)
        return
    elif args.version:
        print("PhotoFrame version: ", __version__)
        print("\nChecking required packages......")  # TODO update list of packages
        required_packages = ['PIL',
                             'pi3d',
                             'yaml',
                             'iptcinfo3',
                             'numpy',
                             'ninepatch',
                             'pi_heif',
                             'defusedxml',
                             'vlc']
        check_packages(required_packages)
        return
    elif args.configfile:
        m = model.Model(args.configfile)
    else:
        m = model.Model()

    v = viewer_display.ViewerDisplay(m.get_viewer_config())
    c = controller.Controller(m, v)
    c.start()
    c.loop()
    c.stop()


if __name__ == "__main__":
    main()
