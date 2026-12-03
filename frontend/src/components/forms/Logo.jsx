import React, { useEffect, useMemo, useState } from 'react';
import { useForm } from 'react-hook-form';
import {
  Box,
  Button,
  Center,
  Divider,
  Group,
  Image,
  Modal,
  Stack,
  Text,
  TextInput,
} from '@mantine/core';
import {
  Dropzone,
  DropzoneAccept,
  DropzoneIdle,
  DropzoneReject,
} from '@mantine/dropzone';
import { FileImage, Upload, X } from 'lucide-react';
import { showNotification } from '../../utils/notificationUtils.js';
import ConfirmationDialog from '../ConfirmationDialog.jsx';
import {
  createLogo,
  getFilenameWithoutExtension,
  getResolver,
  getUpdateLogoErrorMessage,
  getUploadErrorMessage,
  LOGO_NAME_MAX_LENGTH,
  releaseUrl,
  updateLogo,
  uploadLogo,
  validateFileSize,
} from '../../utils/forms/LogoUtils.js';

const LogoForm = ({ logo = null, isOpen, onClose, onSuccess }) => {
  const [logoPreview, setLogoPreview] = useState(null);
  const [uploading, setUploading] = useState(false);
  const [selectedFile, setSelectedFile] = useState(null);
  const [overwriteValues, setOverwriteValues] = useState(null);

  const defaultValues = useMemo(
    () => ({
      name: logo?.name || '',
      url: logo?.url || '',
    }),
    [logo]
  );

  const {
    register,
    handleSubmit,
    formState: { errors, isSubmitting },
    reset,
    setValue,
    watch,
  } = useForm({
    defaultValues,
    resolver: getResolver(),
  });

  const performUpload = async (values, overwrite = false) => {
    try {
      setUploading(true);
      let uploadResponse = null;

      if (selectedFile) {
        try {
          uploadResponse = await uploadLogo(selectedFile, values, overwrite);

          values.name = uploadResponse.name;
          values.url = uploadResponse.url;
        } catch (uploadError) {
          if (uploadError.status === 409 && uploadError.body?.already_exists) {
            setOverwriteValues(values);
            return;
          }
          showNotification({
            title: 'Upload Error',
            message: getUploadErrorMessage(uploadError),
            color: 'red',
          });
          return;
        }
      }

      if (logo) {
        const updatedLogo = await updateLogo(logo, values);
        showNotification({
          title: 'Success',
          message: 'Logo updated successfully',
          color: 'green',
        });
        onSuccess?.({ type: 'update', logo: updatedLogo });
      } else if (!selectedFile) {

        const newLogo = await createLogo(values);
        showNotification({
          title: 'Success',
          message: 'Logo created successfully',
          color: 'green',
        });
        onSuccess?.({ type: 'create', logo: newLogo });
      } else {

        showNotification({
          title: 'Success',
          message: 'Logo uploaded successfully',
          color: 'green',
        });
        onSuccess?.({ type: 'create', logo: uploadResponse });
      }
      onClose();
    } catch (error) {
      showNotification({
        title: 'Error',
        message: getUpdateLogoErrorMessage(logo, error),
        color: 'red',
      });
    } finally {
      setUploading(false);
    }
  };

  const onSubmit = (values) => performUpload(values, false);

  const handleConfirmOverwrite = () => {
    const pending = overwriteValues;
    setOverwriteValues(null);
    if (pending) {
      performUpload(pending, true);
    }
  };

  useEffect(() => {
    reset(defaultValues);
    setLogoPreview(logo?.cache_url || null);
    setSelectedFile(null);
  }, [defaultValues, logo, reset]);

  const handleFileSelect = (files) => {
    if (files.length === 0) {
      console.log('No files selected');
      return;
    }

    const file = files[0];

    if (!validateFileSize(file)) {

      showNotification({
        title: 'Error',
        message: 'File too large. Maximum size is 5MB.',
        color: 'red',
      });
      return;
    }

    setSelectedFile(file);

    const previewUrl = URL.createObjectURL(file);
    setLogoPreview(previewUrl);

    const currentName = watch('name');
    if (!currentName) {
      setValue('name', getFilenameWithoutExtension(file.name));
    }

    setValue('url', 'file://pending-upload');
  };

  const handleUrlChange = (event) => {
    const url = event.target.value;
    setValue('url', url);

    if (selectedFile) {
      setSelectedFile(null);

      releaseUrl(logoPreview);
    }

    if (url && url.startsWith('http')) {
      setLogoPreview(url);
    } else if (!url) {
      setLogoPreview(null);
    }
  };

  const handleUrlBlur = (event) => {
    const urlValue = event.target.value;

    if (!urlValue || watch('name')) {
      return;
    }
    try {
      const url = new URL(urlValue);
      const pathname = url.pathname;
      const filename = pathname.substring(pathname.lastIndexOf('/') + 1);
      const nameWithoutExtension = getFilenameWithoutExtension(filename);
      if (nameWithoutExtension) {
        setValue('name', nameWithoutExtension);
      }
    } catch (error) {

    }
  };

  useEffect(() => {
    return () => releaseUrl(logoPreview);
  }, [logoPreview]);

  return (
    <>
      <Modal
        opened={isOpen}
        onClose={onClose}
        title={logo ? 'Edit Logo' : 'Add Logo'}
        size="md"

        zIndex={1000}
      >
        <form onSubmit={handleSubmit(onSubmit)}>
          <Stack spacing="md">
            {}
            {logoPreview && (
              <Center>
                <Box>
                  <Text size="sm" c="dimmed" mb="xs" ta="center">
                    Preview
                  </Text>
                  <Image
                    src={logoPreview}
                    alt="Logo preview"
                    width={100}
                    height={75}
                    fit="contain"
                    fallbackSrc="/logo.png"
                    style={{
                      transition: 'transform 0.3s ease',
                      cursor: 'pointer',
                      ':hover': {
                        transform: 'scale(1.5)',
                      },
                    }}
                    onMouseEnter={(e) => {
                      e.target.style.transform = 'scale(1.5)';
                    }}
                    onMouseLeave={(e) => {
                      e.target.style.transform = 'scale(1)';
                    }}
                  />
                </Box>
              </Center>
            )}

            {}
            <Box>
              <Text size="sm" fw={500} mb="xs">
                Upload Logo File
              </Text>
              <Dropzone
                onDrop={handleFileSelect}
                loading={uploading}
                accept={{
                  'image/*': [
                    '.png',
                    '.jpg',
                    '.jpeg',
                    '.gif',
                    '.webp',
                    '.bmp',
                    '.svg',
                  ],
                }}
                multiple={false}
                maxSize={5 * 1024 * 1024}
              >
                <Group
                  justify="center"
                  gap="xl"
                  mih={120}
                  style={{ pointerEvents: 'none' }}
                >
                  <DropzoneAccept>
                    <Upload size={50} color="green" />
                  </DropzoneAccept>
                  <DropzoneReject>
                    <X size={50} color="red" />
                  </DropzoneReject>
                  <DropzoneIdle>
                    <FileImage size={50} />
                  </DropzoneIdle>

                  <div>
                    <Text size="xl" inline>
                      {selectedFile
                        ? `Selected: ${selectedFile.name}`
                        : 'Drag image here or click to select'}
                    </Text>
                    <Text size="sm" c="dimmed" inline mt={7}>
                      {selectedFile
                        ? 'File will be uploaded when you click Create/Update'
                        : 'Supports PNG, JPEG, GIF, WebP, SVG files'}
                    </Text>
                  </div>
                </Group>
              </Dropzone>
            </Box>

            <Divider label="OR" labelPosition="center" />

            {}
            <TextInput
              label="Logo URL"
              placeholder="https://example.com/logo.png"
              {...register('url')}
              onChange={handleUrlChange}
              onBlur={handleUrlBlur}
              error={errors.url?.message}
              disabled={!!selectedFile}
            />

            <TextInput
              label="Name"
              placeholder="Enter logo name"
              maxLength={LOGO_NAME_MAX_LENGTH}
              {...register('name')}
              error={errors.name?.message}
            />

            {selectedFile && (
              <Text size="sm" c="blue">
                Selected file: {selectedFile.name} - will be uploaded when you
                submit
              </Text>
            )}

            <Group justify="flex-end" mt="md">
              <Button variant="light" onClick={onClose}>
                Cancel
              </Button>
              <Button type="submit" loading={isSubmitting || uploading}>
                {logo ? 'Update' : 'Create'}
              </Button>
            </Group>
          </Stack>
        </form>
      </Modal>

      <ConfirmationDialog
        opened={!!overwriteValues}
        onClose={() => setOverwriteValues(null)}
        onConfirm={handleConfirmOverwrite}
        title="Logo already exists"
        message={`A logo named "${selectedFile?.name}" already exists. Replace it?`}
        confirmLabel="Replace"
        cancelLabel="Cancel"
        zIndex={1100}
        loading={uploading}
      />
    </>
  );
};

export default LogoForm;
