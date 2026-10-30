/* SPDX-License-Identifier: LGPL-2.1-or-later */
#include <libfprint/fprint.h>
#include "fpi-image.h"
#include "fpi-print.h"
#include "fp-print-private.h"
#include "test-device-fake.h"

static void
test_sigfm_ownership_and_equality (void)
{
  g_autoptr(FpDevice) device = g_object_new (FPI_TYPE_DEVICE_FAKE, NULL);
  g_autoptr(FpImage) image = fp_image_new (64, 64);
  g_autoptr(FpPrint) a = fp_print_new (device);
  g_autoptr(FpPrint) b = fp_print_new (device);
  g_autoptr(FpPrint) restored = NULL;
  g_autoptr(GError) error = NULL;
  g_autofree guchar *serialized = NULL;
  gsize length;

  image->sigfm_info = sigfm_extract (image->data, 64, 64);
  g_assert_nonnull (image->sigfm_info);
  fpi_print_set_type (a, FPI_PRINT_SIGFM);
  fpi_print_set_type (b, FPI_PRINT_SIGFM);
  g_assert_true (fpi_print_add_from_image (a, image, &error));
  g_assert_true (fpi_print_add_from_image (b, image, &error));
  g_assert_no_error (error);
  g_assert_true (a->prints->pdata[0] != image->sigfm_info);
  g_assert_true (a->prints->pdata[0] != b->prints->pdata[0]);
  g_assert_true (fp_print_equal (a, b));

  g_assert_true (fp_print_serialize (a, &serialized, &length, &error));
  restored = fp_print_deserialize (serialized, length, &error);
  g_assert_no_error (error);
  g_assert_nonnull (restored);
  g_assert_true (fp_print_equal (a, restored));
  fpi_print_add_print (b, a);
  g_assert_false (fp_print_equal (a, b));

  /* Free both consumers, then verify that the image's features still live. */
  g_clear_object (&a);
  g_clear_object (&b);
  g_assert_cmpint (sigfm_keypoints_count (image->sigfm_info), ==, 0);
}

static void
test_sigfm_invalid_probe (void)
{
  g_autoptr(FpDevice) device = g_object_new (FPI_TYPE_DEVICE_FAKE, NULL);
  g_autoptr(FpPrint) template = fp_print_new (device);
  g_autoptr(FpPrint) probe = fp_print_new (device);
  g_autoptr(GError) error = NULL;

  fpi_print_set_type (template, FPI_PRINT_SIGFM);
  fpi_print_set_type (probe, FPI_PRINT_NBIS);
  g_assert_cmpint (fpi_print_sigfm_match (template, probe, 40, &error), ==, FPI_MATCH_ERROR);
  g_assert_error (error, FP_DEVICE_ERROR, FP_DEVICE_ERROR_NOT_SUPPORTED);
  g_clear_error (&error);
  g_clear_object (&probe);
  probe = fp_print_new (device);
  fpi_print_set_type (probe, FPI_PRINT_SIGFM);
  g_assert_cmpint (fpi_print_sigfm_match (template, probe, 40, &error), ==, FPI_MATCH_ERROR);
  g_assert_error (error, FP_DEVICE_ERROR, FP_DEVICE_ERROR_DATA_INVALID);
}

static void
test_sigfm_missing_features (void)
{
  g_autoptr(FpDevice) device = g_object_new (FPI_TYPE_DEVICE_FAKE, NULL);
  g_autoptr(FpImage) image = fp_image_new (64, 64);
  g_autoptr(FpPrint) print = fp_print_new (device);
  g_autoptr(GError) error = NULL;

  fpi_print_set_type (print, FPI_PRINT_SIGFM);
  g_assert_false (fpi_print_add_from_image (print, image, &error));
  g_assert_error (error, G_IO_ERROR, G_IO_ERROR_INVALID_DATA);
}

int
main (int argc, char **argv)
{
  g_test_init (&argc, &argv, NULL);
  g_test_add_func ("/print/sigfm/ownership-and-equality", test_sigfm_ownership_and_equality);
  g_test_add_func ("/print/sigfm/invalid-probe", test_sigfm_invalid_probe);
  g_test_add_func ("/print/sigfm/missing-features", test_sigfm_missing_features);
  return g_test_run ();
}
