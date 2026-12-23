### AnyKernel3 Ramdisk Mod Script
## osm0sis @ xda-developers
## Template used by scripts/package.sh. The installer core (tools/, META-INF/)
## comes unmodified from osm0sis/AnyKernel3 at the commit pinned in pins.env.

### AnyKernel setup
# global properties
properties() { '
kernel.string=@KERNEL_STRING@
do.devicecheck=1
do.modules=0
do.systemless=1
do.cleanup=1
do.cleanuponabort=0
device.name1=peridot
device.name2=
device.name3=
supported.versions=
supported.patchlevels=
supported.vendorpatchlevels=
'; } # end properties

### AnyKernel install
# Kernel partition of the currently active slot, and nothing else.
BLOCK=boot;
IS_SLOT_DEVICE=1;
RAMDISK_COMPRESSION=auto;
PATCH_VBMETA_FLAG=auto;

# import functions/variables and setup patching - see for reference (DO NOT REMOVE)
. tools/ak3-core.sh;

ui_print " ";
ui_print "@KERNEL_STRING@";
ui_print "Replaces the kernel inside the active slot only.";
ui_print "Compile-verified, NOT boot-tested by the author.";
ui_print "Keep a backup of your stock image at hand.";
ui_print " ";

# Unpack the existing image without touching its ramdisk, swap in ./Image, write it back.
split_boot;
flash_boot;
## end install
