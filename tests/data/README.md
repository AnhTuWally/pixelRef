# Test data

## GammaChart.exr

From the OpenEXR test images (https://openexr.com/en/latest/test_images/index.html),
repository AcademySoftwareFoundation/openexr-images, file `TestImages/GammaChart.exr`:
https://raw.githubusercontent.com/AcademySoftwareFoundation/openexr-images/main/TestImages/GammaChart.exr

800 x 800, R G B half float, scanline, PXR24 compression, 23,272 bytes, unmodified.
sha256 bb2819850542afae5e2208ba39724c23fe1a07b80b96f4fd093b3c9a3ca8ac2f

Used by the standalone build's smoke test (packaging/build_exe.py) to check that the
bundled OpenEXR and numpy decode a real EXR.

Licence of the openexr-images repository:

    Copyright (c) 2004, Industrial Light & Magic, a division of Lucasfilm
    Entertainment Company Ltd.  Portions contributed and copyright held by
    others as indicated.  All rights reserved.
    
    Redistribution and use in source and binary forms, with or without
    modification, are permitted provided that the following conditions are
    met:
    
        * Redistributions of source code must retain the above
          copyright notice, this list of conditions and the following
          disclaimer.
    
        * Redistributions in binary form must reproduce the above
          copyright notice, this list of conditions and the following
          disclaimer in the documentation and/or other materials provided with
          the distribution.
    
        * Neither the name of Industrial Light & Magic nor the names of
          any other contributors to this software may be used to endorse or
          promote products derived from this software without specific prior
          written permission.
    
    THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS
    IS" AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO,
    THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR
    PURPOSE ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT OWNER OR
    CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL,
    EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED TO,
    PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE, DATA, OR
    PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF
    LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING
    NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF THIS
    SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
    
